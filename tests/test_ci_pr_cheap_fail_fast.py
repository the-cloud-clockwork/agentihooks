import json
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
RELEASE = "Refuse changelog fragments named off the branch or opening without a section heading"
CHEAP = [
    ("select", RELEASE),
    ("lint", "Lint check"),
    ("lint", "Format check"),
]
TOKENS = {"select": "${{ steps.cancel-token.outputs.token }}", "lint": "${{ github.token }}"}
pytestmark = pytest.mark.unit


def _jobs() -> dict[str, Any]:
    return yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())["jobs"]


def _steps(job: str, name: str) -> tuple[dict[str, Any], dict[str, Any]]:
    steps = _jobs()[job]["steps"]
    index = next(index for index, step in enumerate(steps) if step.get("name") == name)
    minted = steps[index + 1].get("uses", "").startswith("actions/create-github-app-token@")
    return steps[index], steps[index + 2 if minted else index + 1]


def _enabled(check: dict[str, Any], cancel: dict[str, Any], event: str, outcome: str, failed: bool = True) -> bool:
    expression = cancel["if"].removeprefix("${{").removesuffix("}}").strip().replace("&&", "and").replace("||", "or")
    return bool(
        eval(
            expression,
            {"__builtins__": {}},
            {
                "failure": lambda: failed,
                "github": SimpleNamespace(event_name=event),
                "steps": {check["id"]: SimpleNamespace(outcome=outcome)},
            },
        )
    )


@pytest.mark.parametrize(("job", "name"), CHEAP)
@pytest.mark.feature("pr-cheap-fail-fast")
def test_exact_failed_cheap_checks_cancel_immediately(job: str, name: str) -> None:
    check, cancel = _steps(job, name)
    assert cancel["name"].startswith("Cancel remaining pull request jobs")
    assert _enabled(check, cancel, "pull_request", "failure")
    assert cancel["env"]["GH_TOKEN"] == TOKENS[job]
    assert _jobs()[job]["permissions"]["actions"] == ("write" if TOKENS[job] == "${{ github.token }}" else "read")


@pytest.mark.parametrize("event", ["push", "merge_group", "workflow_dispatch", "pull_request_target"])
@pytest.mark.feature("pr-cheap-fail-fast")
def test_other_events_never_cancel(event: str) -> None:
    for job, name in CHEAP:
        check, cancel = _steps(job, name)
        assert not _enabled(check, cancel, event, "failure")


@pytest.mark.parametrize("outcome", ["success", "skipped", "cancelled"])
@pytest.mark.feature("pr-cheap-fail-fast")
def test_an_unrelated_failure_does_not_cancel(outcome: str) -> None:
    for job, name in CHEAP:
        check, cancel = _steps(job, name)
        assert not _enabled(check, cancel, "pull_request", outcome)
        assert not _enabled(check, cancel, "pull_request", "failure", failed=False)


@pytest.mark.parametrize(("job", "name"), CHEAP)
@pytest.mark.feature("pr-cheap-fail-fast")
def test_the_failed_check_is_annotated_before_the_same_run_is_cancelled(tmp_path: Path, job: str, name: str) -> None:
    _, cancel = _steps(job, name)
    gh = tmp_path / "gh"
    gh.write_text(
        "#!/usr/bin/env bash\nset -euo pipefail\nprintf '%s\\n' \"$@\" > \"$CANCEL_RECORD\"\nprintf 'cancel called\\n'\n"
    )
    gh.chmod(0o755)
    record = tmp_path / "cancel-args"
    result = subprocess.run(
        ["/bin/bash", "-e", "-c", cancel["run"]],
        env={
            "PATH": f"{tmp_path}:/usr/bin:/bin",
            "CANCEL_RECORD": str(record),
            "GITHUB_REPOSITORY": "o/r",
            "GITHUB_RUN_ID": "41",
            "CHEAP_CHECK": cancel["env"]["CHEAP_CHECK"],
        },
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.splitlines() == [
        f"::error::{name} failed; cancelling remaining pull request jobs.",
        "cancel called",
    ]
    assert record.read_text().splitlines() == ["api", "--method", "POST", "repos/o/r/actions/runs/41/cancel"]
    assert cancel["env"]["GH_TOKEN"] == TOKENS[job]


@pytest.mark.feature("pr-cheap-fail-fast")
def test_selected_tests_keep_parallel_dependencies_and_independent_failure_signal() -> None:
    jobs = _jobs()
    assert jobs["unit-selected"]["needs"] == ["select", "lab-authority"]
    assert jobs["unit-selected"]["strategy"]["fail-fast"] is False
    assert jobs["unit-selected"]["permissions"] == {"contents": "read"}
    assert jobs["select"]["permissions"] == {"actions": "read", "contents": "read"}
    assert "needs.select.result == 'success'" in jobs["unit-selected"]["if"]
    assert "pr-cheap-checks" not in jobs
    assert "pr-cheap-checks" not in jobs["gate-required"]["needs"]
    assert not (ROOT / ".github/workflows/pr-cheap-fail-fast.yml").exists()


@pytest.mark.feature("pr-cheap-fail-fast")
def test_only_the_three_named_cheap_checks_can_cancel() -> None:
    jobs = _jobs()
    found = [
        (job, step["env"]["CHEAP_CHECK"])
        for job, config in jobs.items()
        for step in config.get("steps", [])
        if "api --method POST" in str(step.get("run", "")) and "/actions/runs/$GITHUB_RUN_ID/cancel" in step["run"]
    ]
    assert found == CHEAP


@pytest.mark.feature("pr-changelog-fragment-admission-first")
def test_selection_cancels_with_a_write_token_minted_only_after_its_check_fails() -> None:
    steps = _jobs()["select"]["steps"]
    check, cancel = _steps("select", RELEASE)
    mint = steps[steps.index(check) + 1]
    assert mint["id"] == "cancel-token"
    assert mint["uses"] == "actions/create-github-app-token@v3.2.0"
    assert mint["with"]["permission-actions"] == "write"
    assert mint["if"] == cancel["if"]
    assert not _enabled(check, mint, "pull_request", "success")
    assert _jobs()["select"]["permissions"] == {"actions": "read", "contents": "read"}


@pytest.mark.feature("pr-cheap-fail-fast")
def test_the_behavior_remains_registered_as_an_active_feature() -> None:
    mapping = json.loads((ROOT / "feature-map.json").read_text())
    assert any(feature["id"] == "pr-cheap-fail-fast" for feature in mapping["features"])
    assert not any(feature["id"] == "pr-cheap-fail-fast" for feature in mapping["retired"])
