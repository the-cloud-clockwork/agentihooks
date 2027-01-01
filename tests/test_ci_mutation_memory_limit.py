import json
import os
import subprocess
import sys
from pathlib import Path
from textwrap import dedent
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.ci_mutation.killers import KillMemory
from scripts.ci_mutation.selection import run_stats_with_flake_ledger, run_unit


@pytest.mark.feature("mutation-process-memory-limit")
@pytest.mark.parametrize("result", [0, 1])
def test_each_mutant_records_its_own_peak_address_space_and_resident_memory(
    result: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def run_tests(*args: Any, **kwargs: Any) -> int:
        allocation = bytearray(32 * 1024 * 1024)
        assert allocation[-1] == 0
        return result

    monkeypatch.chdir(tmp_path)
    memory = KillMemory(tmp_path / "killers")
    assert run_unit(run_tests, object(), "sample.__mutmut_1", ["test"], ["test"], memory, object()) == result
    record = json.loads((tmp_path / "mutation-memory.jsonl").read_text())
    assert record["name"] == "sample.__mutmut_1"
    assert record["virtual_bytes"] >= record["resident_bytes"] >= 32 * 1024 * 1024


@pytest.mark.feature("mutation-process-memory-limit")
def test_clean_statistics_record_the_same_memory_measurements(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.ci_mutation.selection import collect_shard_stats
    from scripts.ci_mutation.stats import write_part

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("MUTANT_UNDER_TEST", "parent")
    monkeypatch.delenv("MUTATION_STATS_CACHE", raising=False)
    runner = SimpleNamespace(_pytest_add_cli_args=[], run_stats=lambda **kwargs: 0)
    engine = SimpleNamespace(mutmut=SimpleNamespace(tests_by_mangled_function_name={}, duration_by_test={}))
    output = tmp_path / "stats.json"
    collect_shard_stats(engine, runner, ["test"], output, str(tmp_path / "base"))
    result = json.loads(output.read_text())
    assert result["memory"]["virtual_bytes"] >= result["memory"]["resident_bytes"] > 0
    part = tmp_path / "part.json"
    write_part(part, "key", (0, 1), [result])
    assert json.loads(part.read_text())["results"][0]["memory"] == result["memory"]
    assert not (tmp_path / "mutation-memory.jsonl").exists()


@pytest.mark.feature("mutation-process-memory-limit")
@pytest.mark.parametrize("exit_code, status", [(1, "killed"), (38, "memory limit")])
def test_report_retains_each_mutants_measurements_beside_its_verdict(
    exit_code: int, status: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.ci_mutation.report import collect_results

    monkeypatch.chdir(tmp_path)
    (tmp_path / "hooks").mkdir()
    (tmp_path / "mutants" / "hooks").mkdir(parents=True)
    (tmp_path / "setup.cfg").write_text("[mutmut]\nsource_paths=hooks/\n")
    (tmp_path / "hooks/sample.py").write_text("def value():\n    return 7\n")
    (tmp_path / "mutants/hooks/sample.py").write_text(
        "def x_value__mutmut_orig():\n    return 7\n\ndef x_value__mutmut_1():\n    return 8\n"
    )
    name = "hooks.sample.x_value__mutmut_1"
    (tmp_path / "mutants/hooks/sample.py.meta").write_text(
        json.dumps({"exit_code_by_key": {name: exit_code}, "durations_by_key": {}, "estimated_durations_by_key": {}})
    )
    measured = {"virtual_bytes": 100_000_000, "resident_bytes": 50_000_000}
    (tmp_path / "mutation-memory.jsonl").write_text(
        "\n".join(
            json.dumps(record)
            for record in (
                {"name": name, "virtual_bytes": 1, "resident_bytes": 1},
                {"name": name, **measured},
                {"name": name, "virtual_bytes": 2, "resident_bytes": 2},
            )
        )
        + "\n"
    )
    rows = collect_results(Path("hooks/sample.py"))
    assert rows[0]["status"] == status
    assert rows[0]["memory"] == measured


def memory_program(folder: Path, body: str) -> Any:
    setup = """
import json
import os
import resource
import subprocess
import sys
from pathlib import Path

from scripts.ci_mutation import selection

fields = dict(line.split(":", 1) for line in Path("/proc/self/status").read_text().splitlines())
limit = int(fields["VmSize"].split()[0]) * 1024 + 64 * 1024 * 1024
"""
    process = subprocess.run(
        [sys.executable, "-c", setup + dedent(body)],
        cwd=folder,
        env={**os.environ, "PYTHONPATH": str(Path(__file__).parents[1]), "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"},
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert process.returncode == 0, process.stdout + process.stderr
    return json.loads(process.stdout.splitlines()[-1])


@pytest.mark.feature("mutation-process-memory-limit")
def test_a_memory_limited_fork_leaves_both_sibling_results(tmp_path: Path) -> None:
    statuses = memory_program(
        tmp_path,
        """
        children = selection.forked_children(memory_limit=limit)
        for outcome in (0, 1, 38):
            if children.fork() == 0:
                if outcome == 38:
                    chunks = []
                    while True:
                        chunks.append(bytearray(8 * 1024 * 1024))
                os._exit(outcome)
        print(json.dumps(sorted(os.waitstatus_to_exitcode(children.wait()[1]) for _ in range(3))))
        """,
    )
    assert statuses == [0, 1, 38]


@pytest.mark.feature("mutation-process-memory-limit")
@pytest.mark.parametrize(
    "wrapper",
    [
        "raise",
        "raise RuntimeError('wrapped') from error",
        "raise RuntimeError('wrapped') from None",
        "raise ExceptionGroup('wrapped', [error])",
    ],
)
def test_a_memory_error_captured_by_pytest_is_never_killed(tmp_path: Path, wrapper: str) -> None:
    (tmp_path / "test_allocate.py").write_text(
        "def test_allocate():\n    chunks = []\n    try:\n        while True:\n"
        "            chunks.append(bytearray(8 * 1024 * 1024))\n"
        f"    except MemoryError as error:\n        {wrapper}\n"
    )
    status = memory_program(
        tmp_path,
        """
        import pytest
        from scripts.ci_mutation.memory import MemoryFailures

        fields = dict(line.split(":", 1) for line in Path("/proc/self/status").read_text().splitlines())
        limit = int(fields["VmSize"].split()[0]) * 1024 + 64 * 1024 * 1024
        children = selection.forked_children(memory_limit=limit)
        if children.fork() == 0:
            os._exit(pytest.main(["test_allocate.py", "-q"], plugins=[MemoryFailures()]))
        print(json.dumps(os.waitstatus_to_exitcode(children.wait()[1])))
        """,
    )
    assert status == 38


@pytest.mark.feature("mutation-process-memory-limit")
@pytest.mark.parametrize(
    "wrapper",
    [
        "raise",
        "raise RuntimeError('wrapped') from error",
        "raise RuntimeError('wrapped') from None",
        "raise ExceptionGroup('wrapped', [error])",
    ],
)
def test_an_uncaught_wrapped_allocation_failure_is_never_killed(tmp_path: Path, wrapper: str) -> None:
    body = """
        children = selection.forked_children(memory_limit=limit)
        if children.fork() == 0:
            try:
                chunks = []
                while True:
                    chunks.append(bytearray(8 * 1024 * 1024))
            except MemoryError as error:
                WRAPPER
        print(json.dumps(os.waitstatus_to_exitcode(children.wait()[1])))
    """
    assert memory_program(tmp_path, body.replace("WRAPPER", wrapper)) == 38


@pytest.mark.feature("mutation-process-memory-limit")
def test_exec_children_inherit_the_individual_address_space_limit(tmp_path: Path) -> None:
    status = memory_program(
        tmp_path,
        """
        children = selection.forked_children(memory_limit=limit)
        if children.fork() == 0:
            program = "import resource, sys; assert resource.getrlimit(resource.RLIMIT_AS) == (int(sys.argv[1]),) * 2"
            os._exit(subprocess.call([sys.executable, "-c", program, str(limit)]))
        print(json.dumps(os.waitstatus_to_exitcode(children.wait()[1])))
        """,
    )
    assert status == 0


@pytest.mark.feature("mutation-process-memory-limit")
@pytest.mark.parametrize("other", ["killed", "survived", "no tests", "timeout"])
@pytest.mark.parametrize("reverse", [False, True])
def test_memory_limit_is_preserved_when_another_slice_has_a_verdict(other: str, reverse: bool) -> None:
    from scripts.ci_mutation.merge import combined_grade

    rows = [{"status": "memory limit"}, {"status": other}]
    assert combined_grade(rows[::-1] if reverse else rows)["status"] == "memory limit"


@pytest.mark.feature("mutation-process-memory-limit")
def test_memory_limit_stays_incomplete_on_untouched_lines() -> None:
    from scripts.ci_mutation.report import evaluate

    row = {"name": "sample.__mutmut_1", "status": "memory limit", "lines": [99], "fingerprint": ""}
    assert evaluate("sample.py", [row], {1}, {})["failures"] == [row]


@pytest.mark.feature("mutation-process-memory-limit")
def test_clean_statistics_fail_at_the_same_individual_limit(tmp_path: Path) -> None:
    status = memory_program(
        tmp_path,
        """
        from types import SimpleNamespace

        def run_stats(**kwargs):
            chunks = []
            while True:
                chunks.append(bytearray(8 * 1024 * 1024))

        if os.fork() == 0:
            runner = SimpleNamespace(_pytest_add_cli_args=[], run_stats=run_stats)
            result = selection.run_stats_with_flake_ledger(runner, [], Path("stats.json"), memory_limit=limit)
            os._exit(result)
        print(json.dumps(os.waitstatus_to_exitcode(os.wait()[1])))
        """,
    )
    assert status == 38


@pytest.mark.feature("mutation-process-memory-limit")
def test_clean_statistics_fail_when_an_exec_child_exceeds_the_inherited_limit(tmp_path: Path) -> None:
    (tmp_path / "test_child.py").write_text(
        "import subprocess\nimport sys\n\n"
        "def test_child():\n"
        "    subprocess.run([sys.executable, '-c', "
        '"import resource; from pathlib import Path; '
        "limit = resource.getrlimit(resource.RLIMIT_AS)[0]; "
        "Path('child-limit').write_text(str(limit)); bytearray(limit)\"], check=True)\n"
    )
    result = memory_program(
        tmp_path,
        """
        import pytest
        from collections import defaultdict
        from types import SimpleNamespace

        def run_stats(*, tests):
            return int(pytest.main(tests))

        original = selection.run_stats_with_flake_ledger
        def bounded(runner, tests, output):
            return original(runner, tests, output, memory_limit=limit)
        selection.run_stats_with_flake_ledger = bounded
        engine = SimpleNamespace(mutmut=SimpleNamespace(tests_by_mangled_function_name=defaultdict(set), duration_by_test={}))
        runner = SimpleNamespace(_pytest_add_cli_args=[], run_stats=run_stats)
        try:
            selection.run_stats_buckets(engine, runner, [["test_child.py"]], Path.cwd())
        except SystemExit as error:
            status = error.code
        else:
            status = 0
        recorded = json.loads(Path("stats-0.json").read_text())
        print(json.dumps({"status": status, "stats": recorded["status"], "limit": limit, "child": int(Path("child-limit").read_text())}))
        """,
    )
    assert result["status"] == 1
    assert result["stats"] == 1
    assert result["child"] == result["limit"]
