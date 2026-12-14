import io
import json
import subprocess
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts import ci_queue_order as order
from scripts import ci_watcher_drops
from scripts.swarm import queue_exit

ROOT = Path(__file__).resolve().parents[1]
CREATED = datetime(2026, 12, 3, 9, tzinfo=UTC).timestamp()


@pytest.mark.feature("queue-head-runner-admission")
def test_later_queue_demand_requires_head_admission() -> None:
    jobs = yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())["jobs"]
    assert "queue-order" in jobs, "Later groups can request queue runners before the head's shards start"
    admission = jobs["queue-order"]
    assert admission["if"] == "github.event_name == 'merge_group'"
    assert "anton-oss-light" in admission["runs-on"]
    assert "anton-oss-queue" not in admission["runs-on"]
    assert admission["permissions"] == {"contents": "read"}
    token = next(step for step in admission["steps"] if step.get("id") == "app-token")
    assert token["with"]["permission-actions"] == "read"
    assert token["with"]["permission-contents"] == "read"
    assert admission["steps"][-1]["env"]["GH_TOKEN"] == "${{ steps.app-token.outputs.token }}"
    for name in ("collect", "test-count", "split", "unit"):
        assert "queue-order" in jobs[name]["needs"], name
        assert "github.event_name != 'merge_group' || needs.queue-order.result == 'success'" in jobs[name]["if"], name
    assert jobs["collect"]["needs"] == [*jobs["select"]["needs"][:-1], "graded-base", "queue-order"]
    assert "needs.select" not in jobs["collect"]["if"]


def _archive(plan: str | None) -> bytes:
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        archive.writestr("queue-plan.txt" if plan is not None else "durations.sha256", plan or "legacy")
    return output.getvalue()


@pytest.fixture
def queue(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    run = {
        "id": 10,
        "run_attempt": 1,
        "head_sha": "base",
        "event": "merge_group",
        "head_branch": "gh-readonly-queue/dev/pr-1-root",
        "status": "in_progress",
        "conclusion": None,
    }
    started = "2026-12-03T09:00:00Z"
    jobs = [
        {
            "name": "collect (3.12)",
            "status": "completed",
            "conclusion": "success",
            "runner_id": 1,
            "started_at": started,
        },
        {
            "name": "test-count",
            "status": "completed",
            "conclusion": "skipped",
            "runner_id": None,
            "started_at": started,
        },
        {"name": "split (3.12)", "status": "completed", "conclusion": "success", "runner_id": 2, "started_at": started},
        {"name": "unit (3.12, 1)", "status": "in_progress", "conclusion": None, "runner_id": 3, "started_at": started},
        {"name": "unit (3.12, 2)", "status": "queued", "conclusion": None, "runner_id": 0, "started_at": started},
    ]
    root = "repos/owner/repo"
    responses: dict[str, Any] = {
        f"{root}/git/ref/heads/gh-readonly-queue/dev/pr-2-base": {
            "ref": "refs/heads/gh-readonly-queue/dev/pr-2-base",
            "object": {"sha": "head"},
        },
        f"{root}/compare/base...dev": {"status": "behind"},
        f"{root}/actions/workflows/test.yml/runs?event=merge_group&head_sha=base&per_page=100": {
            "workflow_runs": [run]
        },
        f"{root}/actions/runs/10": run.copy(),
        f"{root}/actions/runs/11": {"id": 11, "created_at": "2026-12-03T09:00:00Z"},
        f"{root}/actions/runs/10/attempts/1/jobs": jobs,
        f"{root}/actions/runs/10/artifacts?per_page=100&name=split-3.12": {
            "artifacts": [{"id": 20, "name": "split-3.12", "expired": False, "created_at": started}]
        },
        f"{root}/actions/artifacts/20/zip": _archive(
            'queue_312={"python-version":"3.12","shard":1},{"python-version":"3.12","shard":2}'
        ),
        "calls": [],
    }

    def api(endpoint: str, *, binary: bool = False) -> list[dict[str, Any]] | bytes:
        responses["calls"].append(endpoint)
        value = responses[endpoint]
        if isinstance(value, Exception):
            raise value
        return value if binary else [value]

    def read_jobs(endpoint: str, size: int) -> list[dict[str, Any]]:
        assert size == 100
        responses["calls"].append(endpoint)
        return responses[endpoint]

    monkeypatch.setattr(order, "api", api)
    monkeypatch.setattr(order, "read_jobs", read_jobs)
    return responses


def _admitted(queue: dict[str, Any], plans: dict[tuple[int, int], set[str] | None] | None = None) -> bool | None:
    return order.admitted(
        "owner/repo", "base", "refs/heads/gh-readonly-queue/dev/pr-2-base", "head", {} if plans is None else plans
    )


@pytest.mark.feature("queue-head-runner-admission")
@pytest.mark.parametrize("status", ["identical", "ahead"])
def test_a_head_or_merged_predecessor_requires_no_queue_wait(queue: dict[str, Any], status: str) -> None:
    queue["repos/owner/repo/compare/base...dev"]["status"] = status
    assert _admitted(queue)
    assert len(queue["calls"]) == 2


@pytest.mark.feature("queue-head-runner-admission")
def test_one_running_head_shard_does_not_release_the_rest(queue: dict[str, Any]) -> None:
    assert not _admitted(queue)


@pytest.mark.feature("queue-head-runner-admission")
def test_every_head_shard_starts_before_descendant_demand_is_released(
    queue: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    plans: dict[tuple[int, int], set[str] | None] = {}
    assert not _admitted(queue, plans)
    assert not capsys.readouterr().out
    queue["repos/owner/repo/actions/runs/10/attempts/1/jobs"][-1].update(status="in_progress", runner_id=4)
    assert _admitted(queue, plans)
    assert capsys.readouterr().out.strip() == "Predecessor run 10 attempt 1 assigned all 2 original shards"
    assert queue["calls"].count("repos/owner/repo/actions/artifacts/20/zip") == 1


@pytest.mark.feature("queue-head-runner-admission")
def test_a_partially_materialized_matrix_stays_held(queue: dict[str, Any]) -> None:
    queue["repos/owner/repo/actions/runs/10/attempts/1/jobs"].pop()
    assert not _admitted(queue)


@pytest.mark.feature("queue-head-runner-admission")
def test_skipped_original_shards_are_not_runner_assignment_evidence(queue: dict[str, Any]) -> None:
    queue["repos/owner/repo/actions/runs/10/attempts/1/jobs"][-1].update(
        status="completed", conclusion="skipped", runner_id=None
    )
    assert not _admitted(queue)


@pytest.mark.feature("queue-head-runner-admission")
def test_missing_predecessor_records_never_grant_admission(queue: dict[str, Any]) -> None:
    queue["repos/owner/repo/actions/workflows/test.yml/runs?event=merge_group&head_sha=base&per_page=100"][
        "workflow_runs"
    ] = []
    assert not _admitted(queue)


@pytest.mark.feature("queue-head-runner-admission")
def test_unrelated_runs_do_not_change_predecessor_identity(queue: dict[str, Any]) -> None:
    runs = queue["repos/owner/repo/actions/workflows/test.yml/runs?event=merge_group&head_sha=base&per_page=100"][
        "workflow_runs"
    ]
    runs.append({**runs[0], "id": 99, "head_branch": "unrelated"})
    assert not _admitted(queue)
    assert "repos/owner/repo/actions/runs/10/attempts/1/jobs" in queue["calls"]


@pytest.mark.feature("queue-head-runner-admission")
def test_the_newest_run_of_the_exact_predecessor_supersedes_an_old_failure(queue: dict[str, Any]) -> None:
    runs = queue["repos/owner/repo/actions/workflows/test.yml/runs?event=merge_group&head_sha=base&per_page=100"][
        "workflow_runs"
    ]
    runs.insert(0, {**runs[0], "id": 9, "status": "completed", "conclusion": "failure"})
    assert not _admitted(queue)
    assert "repos/owner/repo/actions/runs/10/attempts/1/jobs" in queue["calls"]


@pytest.mark.feature("queue-head-runner-admission")
def test_a_split_that_has_not_finished_cannot_release_later_groups(queue: dict[str, Any]) -> None:
    queue["repos/owner/repo/actions/runs/10/attempts/1/jobs"][2].update(status="in_progress", conclusion=None)
    assert not _admitted(queue)
    assert "repos/owner/repo/actions/artifacts/20/zip" not in queue["calls"]


@pytest.mark.feature("queue-head-runner-admission")
def test_a_retried_predecessor_invalidates_the_allocation_snapshot(queue: dict[str, Any]) -> None:
    queue["repos/owner/repo/actions/runs/10/attempts/1/jobs"][-1].update(status="in_progress", runner_id=4)
    queue["repos/owner/repo/actions/runs/10"]["run_attempt"] = 2
    assert not _admitted(queue)


@pytest.mark.feature("queue-head-runner-admission")
@pytest.mark.parametrize("reason", ["failure", "cancelled", "timed_out"])
def test_a_failed_predecessor_never_grants_admission(queue: dict[str, Any], reason: str) -> None:
    run = queue["repos/owner/repo/actions/workflows/test.yml/runs?event=merge_group&head_sha=base&per_page=100"][
        "workflow_runs"
    ][0]
    run.update(status="completed", conclusion=reason)
    with pytest.raises(ValueError, match="did not succeed"):
        _admitted(queue)


@pytest.mark.feature("queue-head-runner-admission")
def test_a_stale_own_queue_ref_stops_admission(queue: dict[str, Any]) -> None:
    queue["repos/owner/repo/git/ref/heads/gh-readonly-queue/dev/pr-2-base"]["object"]["sha"] = "rebuilt"
    with pytest.raises(ValueError, match="no longer current"):
        _admitted(queue)


@pytest.mark.feature("queue-head-runner-admission")
def test_an_api_failure_never_looks_like_an_empty_predecessor_list(queue: dict[str, Any]) -> None:
    queue["repos/owner/repo/compare/base...dev"] = RuntimeError("API unavailable")
    with pytest.raises(RuntimeError, match="API unavailable"):
        _admitted(queue)


@pytest.mark.feature("queue-head-runner-admission")
def test_an_earlier_attempts_plan_cannot_release_a_retried_group(queue: dict[str, Any]) -> None:
    queue["repos/owner/repo/actions/runs/10/artifacts?per_page=100&name=split-3.12"]["artifacts"][0]["created_at"] = (
        "2026-12-02T09:00:00Z"
    )
    assert not _admitted(queue)


@pytest.mark.feature("queue-head-runner-admission")
def test_a_legacy_plan_waits_until_its_predecessor_merges(queue: dict[str, Any]) -> None:
    queue["repos/owner/repo/actions/artifacts/20/zip"] = _archive(None)
    plans: dict[tuple[int, int], set[str] | None] = {}
    assert not _admitted(queue, plans)
    assert not _admitted(queue, plans)
    assert queue["calls"].count("repos/owner/repo/actions/artifacts/20/zip") == 1
    queue["repos/owner/repo/compare/base...dev"]["status"] = "identical"
    assert _admitted(queue, plans)


@pytest.mark.feature("queue-head-runner-admission")
@pytest.mark.parametrize(
    "plan",
    ["queue_312=", 'queue_312={"python-version":"3.12","shard":1},{"python-version":"3.12","shard":1}', "other=1"],
)
def test_an_empty_or_duplicate_shard_plan_is_not_allocation_evidence(plan: str) -> None:
    with pytest.raises(ValueError):
        order.expected_shards(_archive(plan))


@pytest.mark.feature("queue-head-runner-admission")
def test_the_admission_entrypoint_waits_without_holding_a_queue_runner(
    queue: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    event = tmp_path / "event.json"
    event.write_text(
        json.dumps(
            {
                "merge_group": {
                    "base_sha": "base",
                    "head_sha": "head",
                    "head_ref": "refs/heads/gh-readonly-queue/dev/pr-2-base",
                }
            }
        )
    )
    monkeypatch.setenv("GITHUB_EVENT_NAME", "merge_group")
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event))
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repo")
    monkeypatch.setenv("GITHUB_RUN_ID", "11")
    monkeypatch.setattr(order.time, "time", lambda: CREATED + 60)
    sleeps = []

    def sleep(seconds: float) -> None:
        assert not sleeps, "Admission did not release after all predecessor demand started"
        sleeps.append(seconds)
        queue["repos/owner/repo/actions/runs/10/attempts/1/jobs"][-1].update(status="in_progress", runner_id=4)

    monkeypatch.setattr(order.time, "sleep", sleep)
    order.main()
    assert sleeps == [60]


@pytest.mark.feature("queue-removed-group-awaits-cancellation")
def test_a_removed_group_waits_for_cancellation_without_failing_or_admitting(
    queue: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    event = tmp_path / "event.json"
    ref = "refs/heads/gh-readonly-queue/dev/pr-2-base"
    endpoint = f"repos/owner/repo/git/ref/{ref.removeprefix('refs/')}"
    event.write_text(json.dumps({"merge_group": {"base_sha": "base", "head_sha": "head", "head_ref": ref}}))
    monkeypatch.setenv("GITHUB_EVENT_NAME", "merge_group")
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event))
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repo")
    monkeypatch.setenv("GITHUB_RUN_ID", "11")
    monkeypatch.setattr(order.time, "time", lambda: CREATED + 60)
    sleeps = []

    def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        if len(sleeps) == 1:
            queue[endpoint] = subprocess.CalledProcessError(
                1, ["gh", "api", endpoint], stderr=b"gh: Reference does not exist (HTTP 404)\n"
            )
            queue["calls"].clear()
        else:
            raise KeyboardInterrupt("workflow cancelled")

    monkeypatch.setattr(order.time, "sleep", sleep)
    with pytest.raises(KeyboardInterrupt, match="workflow cancelled"):
        order.main()
    assert sleeps == [60, 60]
    assert queue["calls"] == [endpoint]
    output = capsys.readouterr().out
    assert "The queue group has been removed; waiting for workflow cancellation" in output.splitlines()
    assert "admitting this group" not in output


@pytest.mark.feature("queue-removed-group-awaits-cancellation")
@pytest.mark.parametrize("stderr", [b"gh: Forbidden (HTTP 403)", b"gh: API unavailable (HTTP 500)", None])
def test_unclassified_own_ref_errors_still_fail_admission(queue: dict[str, Any], stderr: bytes | None) -> None:
    endpoint = "repos/owner/repo/git/ref/heads/gh-readonly-queue/dev/pr-2-base"
    failure = subprocess.CalledProcessError(1, ["gh", "api", endpoint], stderr=stderr)
    queue[endpoint] = failure
    with pytest.raises(subprocess.CalledProcessError) as caught:
        _admitted(queue)
    assert caught.value is failure


@pytest.mark.feature("queue-head-runner-admission")
def test_admission_rejects_non_queue_events(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request")
    with pytest.raises(ValueError, match="only on merge groups"):
        order.main()


def _queue_entrypoint(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    event = tmp_path / "event.json"
    ref = "refs/heads/gh-readonly-queue/dev/pr-2-base"
    event.write_text(json.dumps({"merge_group": {"base_sha": "base", "head_sha": "head", "head_ref": ref}}))
    monkeypatch.setenv("GITHUB_EVENT_NAME", "merge_group")
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event))
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repo")
    monkeypatch.setenv("GITHUB_RUN_ID", "11")


@pytest.mark.feature("queue-head-runner-admission")
def test_a_never_allocated_predecessor_admits_the_group_at_its_bound_from_creation(
    queue: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _queue_entrypoint(monkeypatch, tmp_path)
    clock = [CREATED + 59.5]
    sleeps: list[float] = []

    def sleep(seconds: float) -> None:
        assert len(sleeps) < 60, "The predecessor wait has no bound"
        sleeps.append(seconds)
        clock[0] += seconds

    monkeypatch.setattr(order.time, "time", lambda: clock[0])
    monkeypatch.setattr(order.time, "sleep", sleep)
    order.main()
    assert clock[0] == CREATED + order.ADMISSION_BOUND_SECONDS
    assert sleeps == [60] * 10 + [0.5]
    assert "repos/owner/repo/actions/runs/11" in queue["calls"]
    output = capsys.readouterr().out.splitlines()
    assert output[-1] == "The 11 minute admission bound since the group was created has passed; admitting this group"
    assert "The predecessor has no unassigned queue demand; admitting this group" not in output


@pytest.mark.feature("queue-head-runner-admission")
def test_a_waiting_group_first_polled_at_its_bound_is_admitted_without_sleeping(
    queue: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _queue_entrypoint(monkeypatch, tmp_path)
    monkeypatch.setattr(order.time, "time", lambda: CREATED + order.ADMISSION_BOUND_SECONDS)
    monkeypatch.setattr(order.time, "sleep", lambda seconds: pytest.fail(f"A group at its bound slept {seconds}s"))
    order.main()
    output = capsys.readouterr().out.splitlines()
    assert output == ["The 11 minute admission bound since the group was created has passed; admitting this group"]


@pytest.mark.feature("queue-head-runner-admission")
def test_a_removed_group_keeps_waiting_for_cancellation_after_the_bound(
    queue: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _queue_entrypoint(monkeypatch, tmp_path)
    endpoint = "repos/owner/repo/git/ref/heads/gh-readonly-queue/dev/pr-2-base"
    queue[endpoint] = subprocess.CalledProcessError(
        1, ["gh", "api", endpoint], stderr=b"gh: Reference does not exist (HTTP 404)\n"
    )
    sleeps: list[float] = []

    def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        if len(sleeps) == 2:
            raise KeyboardInterrupt("workflow cancelled")

    monkeypatch.setattr(order.time, "time", lambda: CREATED + order.ADMISSION_BOUND_SECONDS + 600)
    monkeypatch.setattr(order.time, "sleep", sleep)
    with pytest.raises(KeyboardInterrupt, match="workflow cancelled"):
        order.main()
    assert sleeps == [60, 60]
    assert "admitting this group" not in capsys.readouterr().out


@pytest.mark.feature("queue-head-runner-admission")
def test_a_failed_predecessor_still_fails_admission_after_the_bound(
    queue: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _queue_entrypoint(monkeypatch, tmp_path)
    runs = queue["repos/owner/repo/actions/workflows/test.yml/runs?event=merge_group&head_sha=base&per_page=100"]
    runs["workflow_runs"][0].update(status="completed", conclusion="failure")
    monkeypatch.setattr(order.time, "time", lambda: CREATED + order.ADMISSION_BOUND_SECONDS + 60)
    with pytest.raises(ValueError, match="did not succeed"):
        order.main()


@pytest.mark.feature("queue-head-runner-admission")
def test_the_admission_bound_leaves_the_groups_own_work_inside_the_queue_timeout() -> None:
    rules = json.loads((ROOT / ".github/rulesets/dev-no-delete.json").read_text())["rules"]
    timeout = next(rule["parameters"] for rule in rules if rule["type"] == "merge_queue")
    assert order.QUEUE_CHECK_TIMEOUT_SECONDS == timeout["check_response_timeout_minutes"] * 60
    assert order.GROUP_WORK_SECONDS == 34 * 60, "Green groups took 33.4 minutes at p95 from queue order to the gate"
    assert order.ADMISSION_BOUND_SECONDS == 11 * 60


@pytest.mark.feature("queue-head-runner-admission")
def test_a_successful_completed_predecessor_has_no_remaining_runner_demand(queue: dict[str, Any]) -> None:
    run = queue["repos/owner/repo/actions/workflows/test.yml/runs?event=merge_group&head_sha=base&per_page=100"][
        "workflow_runs"
    ][0]
    run.update(status="completed", conclusion="success")
    queue["repos/owner/repo/actions/runs/10"].update(status="completed", conclusion="success")
    assert _admitted(queue)
    assert "repos/owner/repo/actions/runs/10/attempts/1/jobs" not in queue["calls"]


@pytest.mark.feature("queue-head-runner-admission")
@pytest.mark.parametrize("conclusion", ["failure", "cancelled", "timed_out"])
def test_a_predecessor_failing_during_the_read_invalidates_admission(queue: dict[str, Any], conclusion: str) -> None:
    queue["repos/owner/repo/actions/runs/10/attempts/1/jobs"][-1].update(status="in_progress", runner_id=4)
    queue["repos/owner/repo/actions/runs/10"]["conclusion"] = conclusion
    assert not _admitted(queue)


@pytest.mark.feature("queue-head-runner-admission")
def test_missing_support_jobs_are_not_complete_runner_evidence(queue: dict[str, Any]) -> None:
    del queue["repos/owner/repo/actions/runs/10/attempts/1/jobs"][0]
    assert not _admitted(queue)


@pytest.mark.feature("queue-head-runner-admission")
def test_duplicate_job_records_do_not_establish_complete_allocation(queue: dict[str, Any]) -> None:
    jobs = queue["repos/owner/repo/actions/runs/10/attempts/1/jobs"]
    jobs.append(jobs[0].copy())
    with pytest.raises(ValueError, match="duplicate job"):
        _admitted(queue)


@pytest.mark.feature("queue-head-runner-admission")
def test_only_development_queue_refs_can_request_admission(queue: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="development merge queue"):
        order.admitted("owner/repo", "base", "refs/heads/feature", "head", {})


@pytest.mark.feature("queue-head-runner-admission")
@pytest.mark.parametrize("artifact_state", ["missing", "expired", "duplicate"])
def test_unavailable_or_ambiguous_plans_never_grant_admission(queue: dict[str, Any], artifact_state: str) -> None:
    artifacts = queue["repos/owner/repo/actions/runs/10/artifacts?per_page=100&name=split-3.12"]["artifacts"]
    if artifact_state == "missing":
        artifacts.clear()
    elif artifact_state == "expired":
        artifacts[0]["expired"] = True
    else:
        artifacts.append(artifacts[0].copy())
    assert not _admitted(queue)


@pytest.mark.feature("queue-head-runner-admission")
def test_plan_cache_keeps_predecessor_attempts_separate(queue: dict[str, Any]) -> None:
    plans: dict[tuple[int, int], set[str] | None] = {}
    assert not _admitted(queue, plans)
    run = queue["repos/owner/repo/actions/workflows/test.yml/runs?event=merge_group&head_sha=base&per_page=100"][
        "workflow_runs"
    ][0]
    run["run_attempt"] = 2
    queue["repos/owner/repo/actions/runs/10/attempts/2/jobs"] = queue[
        "repos/owner/repo/actions/runs/10/attempts/1/jobs"
    ]
    queue["repos/owner/repo/actions/artifacts/20/zip"] = _archive(
        'queue_312={"python-version":"3.12","shard":1},{"python-version":"3.12","shard":2},{"python-version":"3.12","shard":3}'
    )
    assert not _admitted(queue, plans)
    assert queue["calls"].count("repos/owner/repo/actions/artifacts/20/zip") == 2
    assert plans[(10, 1)] == {"unit (3.12, 1)", "unit (3.12, 2)"}
    assert plans[(10, 2)] == {"unit (3.12, 1)", "unit (3.12, 2)", "unit (3.12, 3)"}


@pytest.mark.feature("queue-head-runner-admission")
def test_a_replacement_predecessor_run_cannot_reuse_an_old_runs_shorter_plan(queue: dict[str, Any]) -> None:
    plans: dict[tuple[int, int], set[str] | None] = {}
    assert not _admitted(queue, plans)
    runs = queue["repos/owner/repo/actions/workflows/test.yml/runs?event=merge_group&head_sha=base&per_page=100"][
        "workflow_runs"
    ]
    run = {**runs[0], "id": 11}
    runs.append(run)
    jobs = [job.copy() for job in queue["repos/owner/repo/actions/runs/10/attempts/1/jobs"]]
    jobs[-1].update(status="in_progress", runner_id=4)
    jobs.append({"name": "unit (3.12, 3)", "status": "queued", "conclusion": None, "runner_id": 0, "started_at": None})
    queue["repos/owner/repo/actions/runs/11/attempts/1/jobs"] = jobs
    queue["repos/owner/repo/actions/runs/11"] = run.copy()
    queue["repos/owner/repo/actions/runs/11/artifacts?per_page=100&name=split-3.12"] = {
        "artifacts": [{"id": 21, "name": "split-3.12", "expired": False, "created_at": "2026-12-03T09:00:00Z"}]
    }
    queue["repos/owner/repo/actions/artifacts/21/zip"] = _archive(
        'queue_312={"python-version":"3.12","shard":1},{"python-version":"3.12","shard":2},{"python-version":"3.12","shard":3}'
    )
    assert not _admitted(queue, plans)
    assert "repos/owner/repo/actions/artifacts/21/zip" in queue["calls"]


@pytest.mark.feature("queue-head-runner-admission")
def test_a_different_unexpired_artifact_cannot_replace_the_split_plan(queue: dict[str, Any]) -> None:
    artifacts = queue["repos/owner/repo/actions/runs/10/artifacts?per_page=100&name=split-3.12"]["artifacts"]
    artifacts[0]["name"] = "unrelated"
    queue["repos/owner/repo/actions/runs/10/attempts/1/jobs"][-1].update(status="in_progress", runner_id=4)
    assert not _admitted(queue)
    assert "repos/owner/repo/actions/artifacts/20/zip" not in queue["calls"]


@pytest.mark.feature("queue-head-runner-admission")
def test_a_completed_old_attempt_cannot_release_a_retried_predecessor(queue: dict[str, Any]) -> None:
    run = queue["repos/owner/repo/actions/workflows/test.yml/runs?event=merge_group&head_sha=base&per_page=100"][
        "workflow_runs"
    ][0]
    run.update(status="completed", conclusion="success")
    queue["repos/owner/repo/actions/runs/10"].update(run_attempt=2, status="queued", conclusion=None)
    assert not _admitted(queue)


@pytest.mark.parametrize(
    ("attempt", "status", "conclusion"),
    [(2, "completed", "success"), (1, "completed", "failure"), (1, "completed", None), (1, "in_progress", "success")],
)
@pytest.mark.feature("queue-head-runner-admission")
def test_a_completed_success_requires_the_same_fresh_success_snapshot(
    queue: dict[str, Any], attempt: int, status: str, conclusion: str | None
) -> None:
    run = queue["repos/owner/repo/actions/workflows/test.yml/runs?event=merge_group&head_sha=base&per_page=100"][
        "workflow_runs"
    ][0]
    run.update(status="completed", conclusion="success")
    queue["repos/owner/repo/actions/runs/10"].update(run_attempt=attempt, status=status, conclusion=conclusion)
    assert not _admitted(queue)


@pytest.mark.feature("queue-head-runner-admission")
@pytest.mark.parametrize("job_name", ["collect (3.12)", "test-count", "unit (3.12, 1)"])
@pytest.mark.parametrize("conclusion", ["failure", "cancelled", "timed_out"])
def test_failed_assigned_jobs_cannot_release_descendant_demand(
    queue: dict[str, Any], job_name: str, conclusion: str
) -> None:
    jobs = queue["repos/owner/repo/actions/runs/10/attempts/1/jobs"]
    jobs[-1].update(status="in_progress", runner_id=4)
    next(job for job in jobs if job["name"] == job_name).update(status="completed", conclusion=conclusion, runner_id=5)
    assert not _admitted(queue)


@pytest.mark.feature("merge-queue-spares-obsolete-and-requeued-unit-legs")
def test_the_stale_group_wording_matches_every_parser() -> None:
    ref = "refs/heads/gh-readonly-queue/dev/pr-9-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    message = f"The queue group is no longer current: {ref} no longer points at head"
    lowered = message.lower()
    assert ci_watcher_drops.REBUILT in lowered
    assert queue_exit.STALE_GROUP.search(lowered)


@pytest.mark.feature("merge-queue-spares-obsolete-and-requeued-unit-legs")
def test_leg_current_admits_a_ref_that_still_points_at_the_group_head(monkeypatch: pytest.MonkeyPatch) -> None:
    def record(endpoint: str) -> dict[str, Any]:
        assert endpoint == "repos/owner/repo/git/ref/heads/gh-readonly-queue/dev/pr-2-base"
        return {"ref": "refs/heads/gh-readonly-queue/dev/pr-2-base", "object": {"sha": "head"}}

    monkeypatch.setattr(order, "record", record)
    assert order.leg_current("owner/repo", "refs/heads/gh-readonly-queue/dev/pr-2-base", "head") is True


@pytest.mark.feature("merge-queue-spares-obsolete-and-requeued-unit-legs")
def test_leg_current_refuses_a_removed_ref(monkeypatch: pytest.MonkeyPatch) -> None:
    endpoints = []

    def record(endpoint: str) -> dict[str, Any]:
        endpoints.append(endpoint)
        if endpoint == "repos/owner/repo/compare/head...dev":
            return {"status": "diverged"}
        raise subprocess.CalledProcessError(1, ["gh"], stderr=b"gh: Reference does not exist (HTTP 404)\n")

    monkeypatch.setattr(order, "record", record)
    assert order.leg_current("owner/repo", "refs/heads/gh-readonly-queue/dev/pr-2-base", "head") is False
    assert endpoints == [
        "repos/owner/repo/git/ref/heads/gh-readonly-queue/dev/pr-2-base",
        "repos/owner/repo/compare/head...dev",
    ]


@pytest.mark.feature("merge-queue-spares-obsolete-and-requeued-unit-legs")
def test_leg_current_refuses_a_ref_moved_to_another_sha(monkeypatch: pytest.MonkeyPatch) -> None:
    def record(endpoint: str) -> dict[str, Any]:
        return {"ref": "refs/heads/gh-readonly-queue/dev/pr-2-base", "object": {"sha": "rebuilt"}}

    monkeypatch.setattr(order, "record", record)
    assert order.leg_current("owner/repo", "refs/heads/gh-readonly-queue/dev/pr-2-base", "head") is False


@pytest.mark.feature("merge-queue-spares-obsolete-and-requeued-unit-legs")
def test_leg_current_refuses_a_ref_reported_under_another_name(monkeypatch: pytest.MonkeyPatch) -> None:
    def record(endpoint: str) -> dict[str, Any]:
        return {"ref": "refs/heads/gh-readonly-queue/dev/pr-9-other", "object": {"sha": "head"}}

    monkeypatch.setattr(order, "record", record)
    assert order.leg_current("owner/repo", "refs/heads/gh-readonly-queue/dev/pr-2-base", "head") is False


@pytest.mark.feature("merge-queue-spares-obsolete-and-requeued-unit-legs")
def test_leg_current_reraises_an_unclassified_error(monkeypatch: pytest.MonkeyPatch) -> None:
    failure = subprocess.CalledProcessError(1, ["gh"], stderr=b"gh: Forbidden (HTTP 403)\n")

    def record(endpoint: str) -> dict[str, Any]:
        raise failure

    monkeypatch.setattr(order, "record", record)
    with pytest.raises(subprocess.CalledProcessError) as caught:
        order.leg_current("owner/repo", "refs/heads/gh-readonly-queue/dev/pr-2-base", "head")
    assert caught.value is failure


def _leg_env(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, ref: str = "refs/heads/gh-readonly-queue/dev/pr-2-base"
) -> Path:
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repo")
    monkeypatch.setenv("GITHUB_REF", ref)
    monkeypatch.setenv("GITHUB_SHA", "head")
    output = tmp_path / "output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    return output


@pytest.mark.feature("merge-queue-spares-obsolete-and-requeued-unit-legs")
def test_leg_main_admits_a_current_group(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    output = _leg_env(monkeypatch, tmp_path)

    def leg_current(repository: str, ref: str, head: str) -> bool:
        assert (repository, ref, head) == ("owner/repo", "refs/heads/gh-readonly-queue/dev/pr-2-base", "head")
        return True

    monkeypatch.setattr(order, "leg_current", leg_current)
    order.leg_main()
    assert capsys.readouterr().out == ""
    assert output.read_text() == "current=true\n"


@pytest.mark.feature("merge-queue-spares-obsolete-and-requeued-unit-legs")
def test_leg_main_refuses_a_stale_group_with_the_plain_message(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ref = "refs/heads/gh-readonly-queue/dev/pr-2-base"
    output = _leg_env(monkeypatch, tmp_path, ref=ref)

    def leg_current(repository: str, checked_ref: str, head: str) -> bool:
        assert (repository, checked_ref, head) == ("owner/repo", ref, "head")
        return False

    monkeypatch.setattr(order, "leg_current", leg_current)
    order.leg_main()
    out = capsys.readouterr().out
    assert out == f"The queue group is no longer current: {ref} no longer points at head\n"
    assert "::error" not in out
    assert output.read_text() == "current=false\n"


@pytest.mark.feature("merge-queue-spares-obsolete-and-requeued-unit-legs")
def test_leg_main_fails_on_an_unreadable_ref(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    output = _leg_env(monkeypatch, tmp_path)

    def leg_current(repository: str, ref: str, head: str) -> bool:
        assert (repository, ref, head) == ("owner/repo", "refs/heads/gh-readonly-queue/dev/pr-2-base", "head")
        raise subprocess.CalledProcessError(1, ["gh"], stderr=b"gh: Forbidden (HTTP 403)\n")

    monkeypatch.setattr(order, "leg_current", leg_current)
    with pytest.raises(subprocess.CalledProcessError):
        order.leg_main()
    assert capsys.readouterr().out == ""
    assert not output.exists()


@pytest.mark.feature("merge-queue-spares-obsolete-and-requeued-unit-legs")
@pytest.mark.parametrize(
    "error",
    [subprocess.TimeoutExpired(["gh"], 5), KeyError("ref"), IndexError(0), ValueError("json"), OSError("gh")],
)
def test_leg_main_fails_on_every_unreadable_ref_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str], error: Exception
) -> None:
    output = _leg_env(monkeypatch, tmp_path)

    def leg_current(repository: str, ref: str, head: str) -> bool:
        assert (repository, ref, head) == ("owner/repo", "refs/heads/gh-readonly-queue/dev/pr-2-base", "head")
        raise error

    monkeypatch.setattr(order, "leg_current", leg_current)
    with pytest.raises(type(error)):
        order.leg_main()
    assert capsys.readouterr().out == ""
    assert not output.exists()
