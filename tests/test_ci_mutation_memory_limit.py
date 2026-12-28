import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.ci_mutation.killers import KillMemory
from scripts.ci_mutation.selection import run_stats_with_flake_ledger, run_unit


@pytest.mark.feature("mutation-process-memory-limit")
@pytest.mark.parametrize("result", [0, 1])
def test_each_mutant_records_its_own_peak_address_space_and_resident_memory(
    result: int, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    def run_tests(*args: Any, **kwargs: Any) -> int:
        allocation = bytearray(32 * 1024 * 1024)
        assert allocation[-1] == 0
        return result

    memory = KillMemory(tmp_path / "killers")
    assert run_unit(run_tests, object(), "sample.__mutmut_1", ["test"], ["test"], memory, object()) == result
    line = next(line for line in capsys.readouterr().out.splitlines() if line.startswith("MUTATION_MEMORY "))
    record = json.loads(line.removeprefix("MUTATION_MEMORY "))
    assert record["name"] == "sample.__mutmut_1"
    assert record["virtual_bytes"] >= record["resident_bytes"] >= 32 * 1024 * 1024


@pytest.mark.feature("mutation-process-memory-limit")
def test_clean_statistics_record_the_same_memory_measurements(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MUTANT_UNDER_TEST", "parent")
    runner = SimpleNamespace(_pytest_add_cli_args=[], run_stats=lambda **kwargs: 0)
    assert run_stats_with_flake_ledger(runner, ["test"], tmp_path / "stats.json") == 0
    line = next(line for line in capsys.readouterr().out.splitlines() if line.startswith("MUTATION_MEMORY "))
    record = json.loads(line.removeprefix("MUTATION_MEMORY "))
    assert record["name"] == "stats"
    assert record["virtual_bytes"] >= record["resident_bytes"] > 0


@pytest.mark.feature("mutation-process-memory-limit")
def test_report_retains_each_mutants_measurements_beside_its_verdict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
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
        json.dumps({"exit_code_by_key": {name: 1}, "durations_by_key": {}, "estimated_durations_by_key": {}})
    )
    measured = {"virtual_bytes": 100_000_000, "resident_bytes": 50_000_000}
    (tmp_path / "run.log").write_text(
        "Other output\nMUTATION_MEMORY "
        + json.dumps({"name": name, "virtual_bytes": 1, "resident_bytes": 1})
        + "\nMUTATION_MEMORY "
        + json.dumps({"name": name, **measured})
        + "\nMUTATION_MEMORY "
        + json.dumps({"name": name, "virtual_bytes": 2, "resident_bytes": 2})
        + "\n"
    )
    rows = collect_results(Path("hooks/sample.py"))
    assert rows[0]["status"] == "killed"
    assert rows[0]["memory"] == measured
