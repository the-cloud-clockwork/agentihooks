import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.ci_mutation.selection import run_stats_with_flake_ledger, run_unit




@pytest.mark.feature("mutation-process-memory-limit")
@pytest.mark.parametrize("result", [0, 1])
def test_each_mutant_records_its_own_peak_address_space_and_resident_memory(
    result: int, capsys: pytest.CaptureFixture[str]
) -> None:
    def run_tests(*args: Any, **kwargs: Any) -> int:
        allocation = bytearray(32 * 1024 * 1024)
        assert allocation[-1] == 0
        return result

    memory = SimpleNamespace(prepare=lambda name, tests: tests)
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
