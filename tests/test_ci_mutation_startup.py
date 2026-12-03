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
    monkeypatch.setattr(entry, "STARTED", 10.0, raising=False)
    monkeypatch.setattr(stats_cache, "time", SimpleNamespace(monotonic=lambda: 20.0))
    monkeypatch.setattr(entry, "discover_changes", Mock(return_value={}))
    monkeypatch.setattr(entry, "run_gate", Mock(return_value={"failed": False}))
    monkeypatch.setattr(entry.subprocess, "run", Mock(return_value=SimpleNamespace(stdout="head\n")))

    assert entry.main() == 0

    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "Mutation stats phase: gate startup 10.00 s"
    assert lines.count("Mutation stats phase: gate startup 10.00 s") == 1
    assert lines[1] == "Changed Python files: 0"


@pytest.mark.feature("mutation-stats-startup-accounting")
def test_the_generation_phase_includes_collector_module_imports() -> None:
    script = "\n".join(
        [
            "import time",
            "time.monotonic = lambda: 10.0",
            "import scripts.ci_mutation",
            "time.monotonic = lambda: 20.0",
            "from scripts.ci_mutation import selection, stats_cache",
            "time.monotonic = lambda: 30.0",
            "stats_cache.phase('mutant generation', selection.STARTED)",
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
    assert result.stdout == "Mutation stats phase: mutant generation 20.00 s\n"
