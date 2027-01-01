from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from textwrap import dedent
from typing import Any

import pytest


def resident_program(folder: Path, body: str) -> dict[str, Any]:
    setup = """
import json
import mmap
import os
import subprocess
import sys
import time
from pathlib import Path

from scripts.ci_mutation import selection

fields = dict(line.split(':', 1) for line in Path('/proc/self/status').read_text().splitlines())
limit = int(fields['VmRSS'].split()[0]) * 1024 + 64 * 1024 * 1024
"""
    result = subprocess.run(
        [sys.executable, "-c", dedent(setup) + dedent(body)],
        cwd=folder,
        env={**os.environ, "PYTHONPATH": str(Path(__file__).parents[1])},
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return json.loads(result.stdout.splitlines()[-1])


@pytest.mark.feature("mutation-process-memory-limit")
def test_the_production_allowance_is_shared_by_mutant_and_clean_forks(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from scripts.ci_mutation import memory, selection

    assert memory.RESIDENT_BYTES == 1024 * 1024**2
    amounts: list[int | None] = []
    watcher = memory.ResidentWatch

    def observe(amount: int | None) -> memory.ResidentWatch:
        amounts.append(amount)
        return watcher(amount)

    monkeypatch.setattr(memory, "ResidentWatch", observe)
    children = selection.forked_children()
    assert children.watch is not None
    assert children.watch.amount == memory.RESIDENT_BYTES
    assert selection.run_stats_buckets(None, None, [], tmp_path) == []
    assert amounts == [memory.RESIDENT_BYTES, memory.RESIDENT_BYTES]


@pytest.mark.feature("mutation-process-memory-limit")
@pytest.mark.parametrize("stage", ["tasks", "children", "resident"])
@pytest.mark.parametrize("ended", [FileNotFoundError, ProcessLookupError])
def test_a_process_that_ends_during_sampling_does_not_end_the_shard(
    monkeypatch: pytest.MonkeyPatch, stage: str, ended: type[OSError]
) -> None:
    from scripts.ci_mutation import memory

    def tasks(path: Path) -> object:
        if stage == "tasks":
            raise ended("process ended")
        return iter([path / "43"])

    def read(path: Path, *args: object, **kwargs: object) -> str:
        if stage == "children" or path.name == "statm":
            raise ended("process ended")
        return ""

    monkeypatch.setattr(Path, "iterdir", tasks)
    monkeypatch.setattr(Path, "read_text", read)
    if stage == "resident":
        watch = memory.ResidentWatch(None)
        watch.members[42] = {42: 43}
        watch.peaks[42] = 0
        monkeypatch.setattr(memory, "process_exited", lambda descriptor: False)
        assert watch.resident_bytes(42) == 0
    else:
        assert memory.process_children(42) == set()


@pytest.mark.feature("mutation-process-memory-limit")
def test_the_fresh_memory_check_refuses_an_unenforced_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.ci_mutation import memory
    from scripts.feature_checks import mutant_tree_limit

    monkeypatch.setattr(memory.ResidentWatch, "sample", lambda self: None)
    assert mutant_tree_limit._probe() is False
    monkeypatch.setattr(memory, "RESIDENT_BYTES", None)
    assert mutant_tree_limit.held() is False


@pytest.mark.feature("mutation-process-memory-limit")
def test_an_unset_figure_still_records_the_sampled_tree_peak(tmp_path: Path) -> None:
    result = resident_program(
        tmp_path,
        """
from scripts.ci_mutation import memory
memory.RESIDENT_BYTES = None
children = selection.forked_children()
pid = children.fork()
if pid == 0:
    subprocess.run([sys.executable, '-c', 'import time; block=bytearray(32*1024**2); time.sleep(0.5)'], check=True)
    os._exit(0)
status = os.waitstatus_to_exitcode(children.wait()[1])
print(json.dumps({'status': status, 'peak': children.resident_peaks.get(pid, 0), 'own': int(fields['VmRSS'].split()[0])*1024}))
""",
    )
    assert result["status"] == 0
    assert result["peak"] > result["own"]


@pytest.mark.feature("mutation-process-memory-limit")
def test_unlimited_clean_statistics_retain_the_sampled_tree_peak(tmp_path: Path) -> None:
    result = resident_program(
        tmp_path,
        """
from scripts.ci_mutation import memory
memory.RESIDENT_BYTES = None
def collect(runner, test_runner, tests, output, basetemp):
    subprocess.run([sys.executable, '-c', 'import time; block=bytearray(32*1024**2); time.sleep(0.5)'], check=True)
    output.write_text(json.dumps({'status': 0, 'memory': {'resident_bytes': 123}}))
selection.collect_shard_stats = collect
results = selection.run_stats_buckets(None, None, [['healthy']], Path.cwd())
print(json.dumps(results[0]))
""",
    )
    assert result["status"] == 0
    assert result["memory"]["resident_bytes"] == 123
    assert result["memory"]["resident_tree_bytes"] > 32 * 1024**2


@pytest.mark.feature("mutation-process-memory-limit")
def test_tree_records_merge_with_process_peaks_without_losing_either(tmp_path: Path) -> None:
    from scripts.ci_mutation.report import memory_records

    records = tmp_path / "memory.jsonl"
    records.write_text(
        json.dumps({"name": "mutant", "resident_bytes": 10, "virtual_bytes": 40})
        + "\n"
        + json.dumps({"name": "mutant", "resident_tree_bytes": 30})
        + "\n"
        + json.dumps({"name": "mutant", "resident_bytes": 20, "virtual_bytes": 35})
        + "\n"
    )
    assert memory_records(records) == {"mutant": {"resident_bytes": 20, "virtual_bytes": 40, "resident_tree_bytes": 30}}


@pytest.mark.feature("mutation-process-memory-limit")
def test_combined_verdict_retains_the_largest_memory_of_every_slice() -> None:
    from scripts.ci_mutation.merge import combined_grade

    rows = [
        {"status": "survived", "memory": {"resident_bytes": 20, "resident_tree_bytes": 40}},
        {"status": "killed", "memory": {"resident_bytes": 30, "resident_tree_bytes": 35}},
    ]
    assert combined_grade(rows) == {"status": "killed", "memory": {"resident_bytes": 30, "resident_tree_bytes": 40}}


@pytest.mark.feature("mutation-process-memory-limit")
def test_kept_records_retain_tree_peaks_and_accept_older_unmeasured_rows(tmp_path: Path) -> None:
    from scripts.ci_mutation import kept

    source = tmp_path / "sample.py"
    source.write_text("value = 1\n")
    rows = [
        {"name": "measured", "status": "killed", "lines": [1], "memory": {"resident_tree_bytes": 30}},
        {"name": "older", "status": "killed", "lines": [1]},
    ]
    target = tmp_path / "kept.json"
    kept.save(tmp_path, target, [{"keys": {"sample.py": "exact-key"}, "not_mutated": []}], {"sample.py": rows})
    saved = json.loads(target.read_text())["exact-key"]["rows"]
    assert saved == rows
    assert "memory" not in saved[1]


@pytest.mark.feature("mutation-process-memory-limit")
@pytest.mark.parametrize("descendant", [False, True])
def test_a_greedy_resident_tree_ends_alone_and_retains_every_neighbor(tmp_path: Path, descendant: bool) -> None:
    result = resident_program(
        tmp_path,
        f"descendant = {descendant!r}\n"
        + """
children = selection.forked_children(resident_limit=limit)
for outcome in (0, 1, 38):
    if children.fork() == 0:
        if outcome != 38:
            time.sleep(0.35)
            os._exit(outcome)
        greedy = "import time; blocks=[]\\nfor _ in range(256):\\n blocks.append(bytearray(1024*1024)); time.sleep(0.008)"
        if descendant:
            child = subprocess.Popen([sys.executable, '-c', greedy])
            Path('greedy-pid').write_text(str(child.pid))
            child.wait()
        else:
            exec(greedy)
        os._exit(0)
statuses = sorted(os.waitstatus_to_exitcode(children.wait()[1]) for _ in range(3))
pidfile = Path('greedy-pid')
alive = False
if pidfile.exists():
    state = Path('/proc') / pidfile.read_text() / 'stat'
    try:
        alive = state.read_text().split(') ', 1)[1].split()[0] != 'Z'
    except FileNotFoundError:
        pass
print(json.dumps({'statuses': statuses, 'descendant_alive': alive}))
""",
    )
    assert result == {"statuses": [0, 1, 38], "descendant_alive": False}


@pytest.mark.feature("mutation-process-memory-limit")
def test_the_resident_boundary_accepts_an_untouched_large_address_reservation(tmp_path: Path) -> None:
    result = resident_program(
        tmp_path,
        """
children = selection.forked_children(resident_limit=limit)
if children.fork() == 0:
    reservation = mmap.mmap(-1, 5 * 1024**3)
    time.sleep(0.25)
    os._exit(0)
print(json.dumps({'status': os.waitstatus_to_exitcode(children.wait()[1])}))
""",
    )
    assert result["status"] == 0


@pytest.mark.feature("mutation-process-memory-limit")
def test_ordinary_cleanup_signals_its_owned_child_through_a_handle(tmp_path: Path) -> None:
    result = resident_program(
        tmp_path,
        """
import signal
children = selection.forked_children(observe_resident=False)
pid = children.fork()
if pid == 0:
    time.sleep(5)
    os._exit(0)
children.kill(pid, signal.SIGTERM)
print(json.dumps({'status': os.waitstatus_to_exitcode(children.wait()[1])}))
""",
    )
    assert result == {"status": -15}


@pytest.mark.feature("mutation-process-memory-limit")
def test_a_replacement_fork_receives_the_same_resident_boundary(tmp_path: Path) -> None:
    result = resident_program(
        tmp_path,
        """
def retry(pid, status):
    if os.waitstatus_to_exitcode(status) != 24:
        return None
    replacement = children.fork()
    if replacement == 0:
        blocks = []
        for _ in range(256):
            blocks.append(bytearray(1024*1024))
            time.sleep(0.008)
        os._exit(0)
    return replacement
children = selection.forked_children(retry, resident_limit=limit)
original = children.fork()
if original == 0:
    os._exit(24)
pid, status = children.wait()
print(json.dumps({'original': pid == original, 'status': os.waitstatus_to_exitcode(status)}))
""",
    )
    assert result == {"original": True, "status": 38}


@pytest.mark.feature("mutation-process-memory-limit")
def test_the_clean_statistics_tree_uses_the_same_resident_boundary(tmp_path: Path) -> None:
    result = resident_program(
        tmp_path,
        """
def collect(runner, test_runner, tests, output, basetemp):
    if tests == ['greedy']:
        blocks = []
        for _ in range(256):
            blocks.append(bytearray(1024*1024))
            time.sleep(0.008)
    output.write_text(json.dumps({'status': 0}))
selection.collect_shard_stats = collect
failed = False
try:
    selection.run_stats_buckets(None, None, [['healthy'], ['greedy']], Path.cwd(), resident_limit=limit)
except SystemExit:
    failed = True
print(json.dumps({'failed': failed, 'healthy': json.loads(Path('stats-0.json').read_text()), 'greedy': Path('stats-1.json').exists()}))
""",
    )
    assert result == {"failed": True, "healthy": {"status": 0}, "greedy": False}


@pytest.mark.feature("mutation-process-memory-limit")
def test_a_real_mutation_shard_retains_neighbors_after_greedy_mutants(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.ci_mutation.memory import RESIDENT_BYTES
    from scripts.ci_mutation.runner import run_gate
    from tests.test_ci_mutation_selection import _gate_tree

    assert RESIDENT_BYTES == 1024 * 1024**2
    allocation = (
        "import time\nblocks=[]\nfor _ in range(1280):\n blocks.append(bytearray(1024*1024)); time.sleep(0.002)\n"
    )
    for descendant in (False, True):
        root = tmp_path / str(descendant)
        root.mkdir()
        _gate_tree(root, monkeypatch)
        operation = (
            f"subprocess.run([sys.executable, '-c', {allocation!r}], check=True)"
            if descendant
            else f"exec({allocation!r})"
        )
        (root / "scripts/greedy.py").write_text("def value(number):\n    return number + 1\n")
        (root / "scripts/neighbor.py").write_text("def value(number):\n    return number + 1\n")
        (root / "tests/test_greedy.py").write_text(
            "import subprocess\nimport sys\nfrom scripts.greedy import value\n\ndef test_value():\n"
            f"    found = value(1)\n    if found != 2:\n        {operation}\n    assert found == 2\n"
        )
        (root / "tests/test_neighbor.py").write_text(
            "import time\nfrom scripts.neighbor import value\n\ndef test_value():\n    time.sleep(0.25)\n    assert value(1) == 2\n"
        )
        report = run_gate(root, {"scripts/greedy.py": {2}, "scripts/neighbor.py": {2}}, root / "evidence", 90)
        results = {row["path"]: row for row in report["files"]}
        inner = "\n".join(log.read_text(errors="replace")[-3000:] for log in (root / "evidence").rglob("run.log"))
        assert not report["not_mutated"], f"{report['not_mutated']}\n{inner}"
        assert results["scripts/neighbor.py"]["counts"] == {"killed": 2}, report
        assert results["scripts/greedy.py"]["counts"] == {"memory limit": 2}, report
        assert report["failed"] is True
        measured = [row for part in report["graded"] for row in part["rows"]]
        assert len(measured) == 4
        assert all(row["memory"]["resident_tree_bytes"] > 0 for row in measured)
        assert all(
            row["memory"]["resident_tree_bytes"] > RESIDENT_BYTES for row in measured if row["status"] == "memory limit"
        )
        returned = [row["memory"] for row in measured if "resident_bytes" in row["memory"]]
        assert len(returned) >= 2
        assert all(peak["virtual_bytes"] >= peak["resident_bytes"] > 0 for peak in returned)


@pytest.mark.feature("mutation-process-memory-limit")
def test_child_exit_events_do_not_add_a_resident_sample_delay(tmp_path: Path) -> None:
    result = resident_program(
        tmp_path,
        """
from statistics import median
from scripts.ci_mutation import memory
memory.RESIDENT_BYTES = None
def batch(bounded, observe=True):
    start = time.monotonic()
    children = selection.forked_children(resident_limit=limit if bounded else None, observe_resident=observe)
    for _ in range(3):
        if children.fork() == 0:
            time.sleep(0.03)
            os._exit(0)
    statuses = [os.waitstatus_to_exitcode(children.wait()[1]) for _ in range(3)]
    assert statuses == [0, 0, 0]
    return time.monotonic() - start
plain, observed, bounded = [], [], []
for _ in range(5):
    plain.append(batch(False, False))
    observed.append(batch(False))
    bounded.append(batch(True))
print(json.dumps({'plain_seconds': median(plain), 'observed_seconds': median(observed), 'bounded_seconds': median(bounded)}))
""",
    )
    if reports := os.environ.get("PROOF_REPORT_DIR"):
        folder = Path(reports)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "mutation-resident-timing.json").write_text(json.dumps(result) + "\n")
    assert result["observed_seconds"] <= result["plain_seconds"] + 0.05
    assert result["bounded_seconds"] <= result["plain_seconds"] + 0.05
