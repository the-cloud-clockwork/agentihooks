"""Tests for the Lab check workflow: its dispatch trigger, token scope, queue per head and the entry it runs."""

from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts import ci_branch_lanes
from scripts.ci_lab import checks

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]


def workflow() -> dict[Any, Any]:
    """Return the Lab check workflow as parsed YAML."""
    loaded: dict[Any, Any] = yaml.safe_load((ROOT / ".github/workflows/lab-check.yml").read_text())
    return loaded


@pytest.mark.feature("lab-check-workflow")
def test_the_lab_check_workflow_runs_only_on_the_lab_check_dispatch() -> None:
    assert workflow()[True] == {"repository_dispatch": {"types": [checks.EVENT]}}


@pytest.mark.feature("lab-check-workflow")
def test_the_post_job_holds_contents_read_alone() -> None:
    parsed = workflow()
    assert parsed["permissions"] == {"contents": "read"}
    assert list(parsed["jobs"]) == ["post"]
    assert parsed["jobs"]["post"]["permissions"] == {"contents": "read"}


@pytest.mark.feature("lab-check-workflow")
def test_runs_for_one_head_queue_behind_each_other_and_none_is_cancelled() -> None:
    assert workflow()["concurrency"] == {
        "group": "lab-check-${{ github.event.client_payload.sha }}",
        "queue": "max",
        "cancel-in-progress": False,
    }


@pytest.mark.feature("lab-check-workflow")
def test_the_post_job_waits_on_the_shared_hosted_lane_and_the_branch_lane_gate_passes_it() -> None:
    assert workflow()["jobs"]["post"]["concurrency"] == {
        "group": ci_branch_lanes.GROUP,
        "queue": "max",
        "cancel-in-progress": False,
    }
    assert ci_branch_lanes.grade((ROOT / ".github/workflows/lab-check.yml").read_text()) == []


@pytest.mark.feature("lab-check-app-token")
def test_the_post_step_hands_the_poster_a_minted_lab_app_token_and_never_the_workflow_token() -> None:
    steps = workflow()["jobs"]["post"]["steps"]
    mint, post = steps[-2], steps[-1]
    assert steps[0]["with"] == {"persist-credentials": False}
    assert mint.get("id") == "app-token"
    assert mint.get("uses") == "actions/create-github-app-token@v3.2.0"
    assert mint.get("with") == {
        "client-id": "${{ secrets.TCC_CI_CLIENT_ID }}",
        "private-key": "${{ secrets.TCC_CI_APP_PRIVATE_KEY }}",
        "owner": "${{ github.repository_owner }}",
        "repositories": "${{ github.event.repository.name }}",
        "permission-checks": "write",
    }
    assert post["run"] == "python -m scripts.ci_lab.checks"
    assert post["env"] == {"LAB_APP_TOKEN": "${{ steps.app-token.outputs.token }}"}
    text = (ROOT / ".github/workflows/lab-check.yml").read_text()
    assert "github.token" not in text
    assert "GITHUB_TOKEN" not in text
