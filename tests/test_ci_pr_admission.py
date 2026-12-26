from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts.size_limits import RUFF_VERSION

pytestmark = pytest.mark.unit


@pytest.fixture
def jobs():
    root = Path(__file__).resolve().parents[1]
    return yaml.safe_load((root / ".github/workflows/test.yml").read_text())["jobs"]


def test_both_unit_routes_wait_for_the_checked_selection(jobs: dict[str, Any]) -> None:
    for name in ("unit", "unit-selected"):
        assert "select" in jobs[name]["needs"]
        assert "needs.select.outputs.scope" in jobs[name]["if"]
    assert "github.event_name != 'pull_request'" in jobs["split"]["if"]
    assert jobs["select"]["needs"] == ["reuse", "admission", "queue-order"]
    assert jobs["select"]["permissions"] == {"actions": "read", "contents": "read"}
    selected = jobs["unit-selected"]
    assert selected["needs"] == ["select", "lab-authority"]
    assert "needs.select.result == 'success'" in selected["if"]
    assert selected["strategy"]["fail-fast"] is False
    assert selected["permissions"] == {"contents": "read"}


def test_pull_request_selection_clones_the_repository_once(jobs):
    steps = jobs["select"]["steps"]
    clones = [
        step
        for step in steps
        if step.get("uses") == "actions/checkout@v4" and "pull_request" in step.get("if", "pull_request")
    ]
    assert [step["with"]["path"] for step in clones] == ["provenance-grader"]


def test_the_lock_the_runner_image_smoke_reads_pins_the_lint_ruff() -> None:
    lock = Path(__file__).resolve().parents[1] / ".github/test-requirements.lock"
    assert f"ruff=={RUFF_VERSION}" in lock.read_text().splitlines()
