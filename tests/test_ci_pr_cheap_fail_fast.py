import json
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/pr-cheap-fail-fast.yml"
RELEASE = "Refuse changelog fragments named off the branch or opening without a section heading"
CHEAP = [
    ("select", "Lint before shard admission"),
    ("select", "Format before shard admission"),
    ("lint", "Lint check"),
    ("lint", "Format check"),
    ("lint-actions", RELEASE),
    ("pr-cheap-checks", "Lint check"),
    ("pr-cheap-checks", "Format check"),
    ("pr-cheap-checks", RELEASE),
]
pytestmark = [pytest.mark.unit, pytest.mark.feature("pr-cheap-fail-fast")]


def _job(name: str, step: str = "", outcome: str = "success", status: str = "completed") -> dict[str, Any]:
    return {
        "name": name,
        "status": status,
        "conclusion": outcome if status == "completed" else None,
        "steps": [{"name": step, "conclusion": outcome}],
        "html_url": "https://github.com/o/r/actions/runs/41/job/7",
    }


def _observe(
    jobs: list[dict[str, Any]],
    *,
    event: str = "pull_request",
    status: str = "in_progress",
    attempt: int = 2,
    later: list[dict[str, Any]] | None = None,
) -> list[list[Any]]:
    workflow = yaml.safe_load(WORKFLOW.read_text())
    script = workflow["jobs"]["cancel"]["steps"][0]["with"]["script"]
    source = {"id": 41, "event": event, "run_attempt": 2, "path": ".github/workflows/test.yml"}
    run = {**source, "status": status, "run_attempt": attempt}
    snapshots = [{"run": run, "jobs": jobs}]
    snapshots.extend(later or [{"run": {**run, "status": "completed"}, "jobs": jobs}])
    result = subprocess.run(
        ["node", str(ROOT / "tests/fixtures/pr_cheap_fail_fast/observer.cjs")],
        input=json.dumps({"script": script, "source": source, "snapshots": snapshots}),
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(result.stdout)


def test_selected_tests_keep_parallel_dependencies_and_independent_failure_signal() -> None:
    jobs = yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())["jobs"]
    assert jobs["unit-selected"]["needs"] == ["select", "lab-verdict"]
    assert jobs["unit-selected"]["strategy"]["fail-fast"] is False


@pytest.mark.parametrize(("job", "step"), CHEAP)
def test_a_completed_cheap_failure_cancels_only_its_run(job: str, step: str) -> None:
    calls = _observe([_job(job, step, "failure")])
    assert [args for name, args in calls if name == "cancel"] == [{"owner": "o", "repo": "r", "run_id": 41}]
    assert [args for name, args in calls if name == "paginate"] == [
        {"owner": "o", "repo": "r", "run_id": 41, "attempt_number": 2, "per_page": 100}
    ]


@pytest.mark.parametrize(
    ("job", "step", "outcome"),
    [
        ("unit-selected (3.12, 1)", "Run tests", "failure"),
        ("lint", "Check every pull request job is a need of Gate Required", "failure"),
        ("lint-actions", "Run every Swarm Ledger dashboard query against this head's metrics tables", "failure"),
        ("unit-selected (3.12, 1)", "Lint check", "failure"),
        ("lint-actions", RELEASE, "cancelled"),
        ("lint", "Format check", "success"),
    ],
)
def test_other_failures_and_successful_cheap_checks_do_not_cancel(job: str, step: str, outcome: str) -> None:
    assert not any(name == "cancel" for name, _ in _observe([_job(job, step, outcome)]))


@pytest.mark.parametrize("event", ["push", "merge_group", "workflow_dispatch", "pull_request_target"])
def test_only_pull_request_runs_are_eligible(event: str) -> None:
    assert _observe([_job("lint", "Lint check", "failure")], event=event) == []


def test_a_new_attempt_and_a_completed_run_are_not_cancelled() -> None:
    for fields in [{"attempt": 3}, {"status": "completed"}]:
        assert not any(
            name in {"jobs", "cancel"} for name, _ in _observe([_job("lint", "Lint check", "failure")], **fields)
        )


def test_a_running_failed_job_finishes_before_cancellation_preserves_its_failure() -> None:
    run = {
        "id": 41,
        "event": "pull_request",
        "run_attempt": 2,
        "status": "in_progress",
        "path": ".github/workflows/test.yml",
    }
    calls = _observe(
        [_job("lint-actions", RELEASE, "failure", "in_progress")],
        later=[{"run": run, "jobs": [_job("lint-actions", RELEASE, "failure")]}],
    )
    assert [args for name, args in calls if name == "sleep"] == [10000]
    assert len([name for name, _ in calls if name == "cancel"]) == 1


def test_a_failure_after_the_first_page_is_not_missed() -> None:
    jobs = [_job(f"unit-selected (3.12, {leg})") for leg in range(100)]
    calls = _observe([*jobs, _job("lint-actions", RELEASE, "failure")])
    assert len([name for name, _ in calls if name == "cancel"]) == 1


def test_green_cheap_jobs_end_observation_without_waiting_for_units() -> None:
    calls = _observe(
        [
            _job("select"),
            _job("pr-cheap-checks"),
            _job("lint", outcome="skipped"),
            _job("lint-actions"),
            _job("unit-selected (3.12, 1)", status="in_progress"),
        ]
    )
    assert not any(name in {"sleep", "cancel"} for name, _ in calls)


def test_privileged_observation_uses_only_metadata_from_the_named_workflow() -> None:
    workflow = yaml.safe_load(WORKFLOW.read_text())
    trigger = workflow.get("on", workflow.get(True))
    assert trigger == {"workflow_run": {"workflows": ["Tests"], "types": ["in_progress"]}}
    assert workflow["permissions"] == {"actions": "write"}
    job = workflow["jobs"]["cancel"]
    assert job["if"] == "github.event.workflow_run.event == 'pull_request'"
    assert len(job["steps"]) == 1
    assert job["steps"][0]["uses"] == "actions/github-script@v8"
    assert "needs" not in job


def test_a_prompt_shared_cheap_job_does_not_wait_for_later_controls() -> None:
    calls = _observe(
        [
            _job("lint-actions", RELEASE, "failure", "in_progress"),
            _job("pr-cheap-checks", RELEASE, "failure"),
        ]
    )
    assert not any(name == "sleep" for name, _ in calls)
    assert len([name for name, _ in calls if name == "cancel"]) == 1


def test_prompt_checks_share_the_canonical_steps_without_later_controls() -> None:
    jobs = yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())["jobs"]
    steps = jobs["pr-cheap-checks"]["steps"]
    lint = next(step for step in jobs["lint"]["steps"] if step.get("name") == "Lint check")
    formatting = next(step for step in jobs["lint"]["steps"] if step.get("name") == "Format check")
    release = next(step for step in jobs["lint-actions"]["steps"] if step.get("name") == RELEASE)
    assert steps[steps.index(lint) :] == [lint, formatting, release]
    assert jobs["pr-cheap-checks"]["permissions"] == {"contents": "read"}
    assert "pr-cheap-checks" in jobs["gate-required"]["needs"]


def test_feature_and_runner_classes_remain_active() -> None:
    mapping = json.loads((ROOT / "feature-map.json").read_text())
    assert any(feature["id"] == "pr-cheap-fail-fast" for feature in mapping["features"])
    assert not any(feature["id"] == "pr-cheap-fail-fast" for feature in mapping["retired"])
    classes = json.loads((ROOT / ".github/runner-classes.json").read_text())
    assert classes["pr-cheap-fail-fast.yml/cancel"] == "light"
    assert classes["test.yml/pr-cheap-checks"] == "light"
