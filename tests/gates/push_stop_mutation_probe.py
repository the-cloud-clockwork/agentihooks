import ast
import json
import os
import subprocess
from pathlib import Path

import pytest

from scripts.ci_mutation import runner
from scripts.ci_mutation.stats import SharedStats


def test_mutation_planning_runs_the_dirty_then_clean_stop_executor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = Path(__file__).resolve().parents[2]
    source = "scripts/gates/push_stop.py"
    node = "tests/gates/test_push_stop_executor.py::test_dirty_work_is_refused_and_a_clean_pushed_worktree_with_its_pull_request_stops_freely"
    folder = Path(os.environ["PROOF_REPORT_DIR"]) / "push-stop-mutation-planning"
    folder.mkdir(parents=True)
    function = next(
        item
        for item in ast.walk(ast.parse((root / source).read_text()))
        if isinstance(item, ast.FunctionDef) and item.name == "left"
    )

    def selected_tests(source_root: Path, path: Path) -> list[str]:
        return [node]

    monkeypatch.setattr(runner, "select_tests", selected_tests)
    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
    monkeypatch.setenv("MUTATION_STATS_CACHE", str(tmp_path / "cold-cache"))
    monkeypatch.setenv("MUTATION_STATS_ROOT", str(root))
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip()
    report = runner.run_gate(
        root,
        {source: {function.body[-1].lineno}},
        folder / "gate",
        600,
        stats=SharedStats(folder / "stats", head, (0, 1)),
    )
    assert not report["failed"], report
    part = json.loads((folder / "stats/group-0/part-0.json").read_text())
    durations = {test: seconds for result in part["results"] for test, seconds in result["durations"].items()}
    assert set(durations) == {f"{node}[0.1]", f"{node}[10]"}
    assert all(result["status"] == 0 for result in part["results"])
    print(json.dumps({"durations": durations, "baseline": "passed"}))
