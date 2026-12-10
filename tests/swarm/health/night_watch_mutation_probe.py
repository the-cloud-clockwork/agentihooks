import ast
import json
import os
import subprocess
from pathlib import Path

import pytest

from scripts.ci_mutation import runner
from scripts.ci_mutation.stats import SharedStats


def test_parent_alert_mutations_are_detected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = Path(__file__).resolve().parents[3]
    source = "scripts/swarm/health/night_watch.py"
    folder = Path(os.environ["PROOF_REPORT_DIR"]) / "night-watch-alert-mutation"
    folder.mkdir(parents=True)
    function = next(
        item
        for item in ast.walk(ast.parse((root / source).read_text()))
        if isinstance(item, ast.FunctionDef) and item.name == "_alert"
    )

    def selected_tests(source_root: Path, path: Path) -> list[str]:
        return ["tests/swarm/health/test_night_watch_alerts.py"]

    monkeypatch.setattr(runner, "select_tests", selected_tests)
    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
    monkeypatch.setenv("MUTATION_STATS_CACHE", str(tmp_path / "cold-cache"))
    monkeypatch.setenv("MUTATION_STATS_ROOT", str(root))
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip()
    assert function.end_lineno is not None
    report = runner.run_gate(
        root,
        {source: set(range(function.lineno, function.end_lineno + 1))},
        folder / "gate",
        600,
        stats=SharedStats(folder / "stats", head, (0, 1)),
    )
    print(json.dumps(report, sort_keys=True))
    assert not report["failed"], report
