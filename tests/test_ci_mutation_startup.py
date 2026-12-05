import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from scripts.ci_mutation import __main__ as entry
from scripts.ci_mutation import stats_cache


@pytest.mark.feature("mutation-stats-startup-accounting")
@pytest.mark.parametrize("stats", [False, True])
def test_stats_and_shards_report_startup_before_their_first_selection_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], stats: bool
) -> None:
    monkeypatch.chdir(tmp_path)
    arguments = ["gate"]
    if stats:
        arguments += ["--stats", str(tmp_path / "stats"), "--stats-part", "0"]
    monkeypatch.setattr(sys, "argv", arguments)
    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
    monkeypatch.delenv("MUTATION_STATS_CACHE", raising=False)
    clock = [20.0]
    monkeypatch.setattr(entry, "STARTED", 10.0, raising=False)
    monkeypatch.setattr(entry, "monotonic", lambda: clock[0], raising=False)
    monkeypatch.setattr(stats_cache, "time", SimpleNamespace(monotonic=lambda: clock[0]))

    def discover(root: Path, bases: list[str] | str, head: str) -> dict:
        clock[0] = 27.0
        return {}

    monkeypatch.setattr(entry, "discover_changes", discover)
    monkeypatch.setattr(entry, "run_gate", Mock(return_value={"failed": False}))
    monkeypatch.setattr(entry.subprocess, "run", Mock(return_value=SimpleNamespace(stdout="head\n")))

    assert entry.main() == 0

    lines = capsys.readouterr().out.splitlines()
    if stats:
        assert lines[:3] == [
            "Mutation stats phase: gate startup 10.00 s",
            "Mutation stats phase: change discovery 7.00 s",
            "Changed Python files: 0",
        ]
    else:
        assert lines[:2] == ["Mutation shard startup: 10.00 s", "Changed Python files: 0"]
        assert not any(line.startswith("Mutation stats phase:") for line in lines)


@pytest.mark.feature("mutation-stats-startup-accounting")
@pytest.mark.parametrize("mutants", [False, True])
def test_collector_startup_is_separate_from_mutant_generation(tmp_path: Path, mutants: bool) -> None:
    codes = "{'mutant': 1}" if mutants else "{}"
    script = "\n".join(
        [
            "import time",
            "from types import SimpleNamespace",
            "from unittest.mock import Mock, patch",
            "time.monotonic = lambda: 10.0",
            "import scripts.ci_mutation",
            "time.monotonic = lambda: 20.0",
            "from scripts.ci_mutation import selection",
            "time.monotonic = lambda: 30.0",
            "config = SimpleNamespace(source_paths=[], pytest_add_cli_args_test_selection=[])",
            f"data = SimpleNamespace(load=Mock(), exit_code_by_key={codes})",
            "runner = SimpleNamespace(SourceFileMutationData=Mock(return_value=data), Config=SimpleNamespace(get=lambda: config))",
            "with patch.object(selection, 'worker_count', return_value=1), "
            "patch.object(selection, 'split_files', return_value=[[]]), "
            "patch.object(selection, 'collect_stats_with_flake_ledger', return_value=[]), "
            "patch.object(selection, 'write_part'):",
            "    try:",
            f"        selection.load_or_collect_stats(runner, Mock(), ['module.py'], 'collect', ({str(tmp_path / 'part.json')!r}, 'key', '0', '1'))",
            "    except SystemExit as error:",
            "        assert error.code == 0",
        ]
    )
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=Path(__file__).resolve().parents[1],
        env={**os.environ, "PYTHONNOUSERSITE": "1"},
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    expected = "Mutation stats phase: collector startup 10.00 s\n"
    if mutants:
        expected += "Mutation stats phase: mutant generation 10.00 s\n"
    assert result.stdout == expected
