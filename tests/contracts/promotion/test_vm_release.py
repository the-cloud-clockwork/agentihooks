import subprocess
from pathlib import Path
from typing import Any

import pytest

from tests.carried_jobs import viewed

ROOT = Path(__file__).resolve().parents[3]


@pytest.mark.feature("vm-release-raises-antoncore-version")
def test_a_release_raises_the_automation_vm_version_through_an_antoncore_dev_pull_request() -> None:
    result = subprocess.run(
        ["node", "--test", str(Path(__file__).with_name("vm_release.cjs"))],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.feature("vm-release-raises-antoncore-version")
def test_every_published_stable_release_starts_the_raise_with_its_tag() -> None:
    workflow: Any = viewed("vm-release.yml")
    triggers = workflow.get("on", workflow.get(True))
    assert triggers["push"] == {"branches": ["dev"]}
    assert triggers["release"] == {"types": ["published"]}
    assert triggers["schedule"] == [{"cron": "7,37 * * * *"}]
    assert triggers["workflow_dispatch"]["inputs"]["release"]["required"] is True
    job = workflow["jobs"]["raise"]
    assert job["if"] == (
        "github.event_name != 'release' || (!github.event.release.prerelease && !github.event.release.draft)"
    )
    mint = next(step for step in job["steps"] if step.get("id") == "app-token")
    assert mint["with"]["repositories"] == "antoncore"
    assert mint["with"]["permission-contents"] == "write"
    assert mint["with"]["permission-pull-requests"] == "write"
    assert mint["with"]["permission-actions"] == "read"
    assert job["timeout-minutes"] == 5
    script = job["steps"][-1]
    read = next(step for step in job["steps"] if step.get("id") == "release")
    assert read["env"]["REQUESTED"] == "${{ inputs.release || github.event.release.tag_name }}"
    assert "releases/latest" in read["run"]
    assert script["env"]["RELEASE"] == "${{ steps.release.outputs.tag }}"
    assert script["with"]["github-token"] == "${{ steps.app-token.outputs.token }}"
    assert "require('./.github/scripts/vm_release.cjs')" in script["with"]["script"]
