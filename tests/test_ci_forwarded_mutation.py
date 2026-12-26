import json
import os
import subprocess
from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit


def _jobs():
    path = Path(__file__).resolve().parents[1] / ".github/workflows/test.yml"
    return yaml.safe_load(path.read_text())["jobs"]


@pytest.mark.parametrize("event", ["pull_request", "workflow_dispatch"])
@pytest.mark.parametrize("forwarded", ["true", "false", ""])
@pytest.mark.parametrize("plan", ["success", "failure", "skipped", "cancelled"])
@pytest.mark.parametrize("stats", ["success", "failure", "skipped", "cancelled"])
def test_required_gate_grades_forwarded_reports_and_real_statistics(event, forwarded, plan, stats):
    step = _jobs()["gate-required"]["steps"][-1]
    required = [
        "select",
        "collect",
        "test-count",
        "lint",
        "lint-actions",
        "type-gate",
        "docs",
        "semgrep",
        "sonar",
        "writer-lock",
    ]
    needs = {name: {"result": "success"} for name in required}
    needs["select"]["outputs"] = {"scope": "none"}
    needs["mutation-plan"] = {"result": plan, "outputs": {"forwarded": forwarded}}
    needs["mutation-stats"] = {"result": stats}
    needs["mutation"] = {"result": "skipped"}
    result = subprocess.run(
        ["bash", "-e", "-c", step["run"]],
        env=dict(os.environ, NEEDS=json.dumps(needs), EVENT=event, MUTATION="true", INLINE="true"),
        capture_output=True,
        text=True,
    )
    passes = plan == "success" and (stats == "success" or (stats == "skipped" and forwarded == "true"))
    assert (result.returncode == 0) == passes, result.stdout + result.stderr
