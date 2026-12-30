import json
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts.swarm import queue_exit
from scripts.swarm.store import SwarmError

URL = "https://github.com/o/r/pull/7"
SINCE = 1_792_350_000_000
PATH = "repos/o/r/actions/runs?event=merge_group&created=>=2026-10-18T19:00:00Z&per_page=100&page={page}"


COMMITTED = "2026-10-20T08:00:00Z"
FRESH = "repos/o/r/actions/runs?event=merge_group&created=>=2026-10-20T08:00:00Z&per_page=100&page=1"
UNIT = "unit (3.12, 1)"


def run_of(number, conclusion, name="Tests", run_id=1, group="g1", created="2026-10-20T09:00:00Z"):
    return {
        "id": run_id,
        "name": name,
        "conclusion": conclusion,
        "head_branch": f"gh-readonly-queue/dev/pr-{number}-{'b' * 40}",
        "head_sha": group,
        "created_at": created,
        "html_url": f"https://github.com/o/r/actions/runs/{run_id}",
    }


def jobs_path(run_id, page=1):
    return f"repos/o/r/actions/runs/{run_id}/jobs?per_page=100&page={page}"


def gate_summary(conclusion: str = "failure") -> dict[str, str]:
    return {"name": "Queue gate summary", "conclusion": conclusion}


def runner(
    *pages: list[Any], total: int | None = None, code: int = 0, jobs: dict[int, list[list[Any]]] | None = None
) -> Any:
    calls = []

    def run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(command)
        path = command[2]
        if "/jobs?" in path:
            listed = (jobs or {}).get(int(path.split("/runs/")[1].split("/")[0]), [[]])
            page = listed[int(path.rsplit("page=", 1)[1]) - 1]
            named = [
                job if isinstance(job, dict) else {"name": UNIT, "conclusion": job, "started_at": None} for job in page
            ]
            body = {"total_count": sum(map(len, listed)), "jobs": named}
        elif "/commits/" in path:
            body = {"commit": {"committer": {"date": COMMITTED}}}
        else:
            page = pages[sum("actions/runs?" in call[2] for call in calls) - 1]
            body = {"total_count": sum(map(len, pages)) if total is None else total, "workflow_runs": page}
        return subprocess.CompletedProcess(command, code, stdout=json.dumps(body), stderr="boom" if code else "")

    run.calls = calls
    return run


def infrastructure_runner(
    conclusion: str,
    jobs: list[dict[str, Any]],
    logs: dict[int, str | None],
    pages: list[list[dict[str, Any]]] | None = None,
    code: int = 0,
) -> Any:
    base = runner([run_of(7, conclusion, run_id=5)], jobs={5: pages if pages is not None else [jobs]})

    def run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if command[2].endswith("/logs"):
            job_id = int(command[2].split("/jobs/")[1].split("/")[0])
            assert command == ["gh", "api", f"repos/o/r/actions/jobs/{job_id}/logs", "--allow-escape-sequences"]
            assert kwargs.get("capture_output") is True
            assert kwargs.get("text") is True
            timeout = kwargs.get("timeout")
            assert isinstance(timeout, (int, float)) and 0 < timeout <= queue_exit.merge_queue.TIMEOUT
            log = logs.get(job_id)
            return subprocess.CompletedProcess(
                command, 1 if log is None else code, log or "", "missing log" if log is None else ""
            )
        return base(command, **kwargs)

    return run


@pytest.mark.feature("merge-queue-infrastructure-requeue")
@pytest.mark.parametrize("conclusion", ["failure", "cancelled", "timed_out"])
@pytest.mark.parametrize(
    "log",
    [
        "##[error]The action 'Run tests' has timed out after 12 minutes.",
        "##[error]The runner has lost communication with the server.",
        "##[error]The operation was canceled.",
        "\x1b[31m##[error]The action 'Run tests' has timed out after 12 minutes.\x1b[0m",
    ],
    ids=["timeout", "runner-loss", "cancellation", "colored-timeout"],
)
def test_infrastructure_only_last_group_allows_unchanged_head(conclusion: str, log: str) -> None:
    jobs = [{"id": 7, "name": UNIT, "conclusion": "failure"}, gate_summary()]
    run = infrastructure_runner(conclusion, jobs, {7: log})
    assert queue_exit.require_fresh(URL, "abc", run) is None


@pytest.mark.feature("merge-queue-infrastructure-requeue")
def test_timeout_with_derived_unit_lost_refusal_allows_unchanged_head() -> None:
    jobs = [
        {"id": 7, "name": UNIT, "conclusion": "failure"},
        {"id": 8, "name": "unit-lost", "conclusion": "failure"},
        gate_summary(),
    ]
    logs = {
        7: "##[error]The action 'Run tests' has timed out after 12 minutes.",
        8: '{"rerun":[],"reason":"failed without a runner loss signature: unit (3.12, 1)"}\n##[error]Process completed with exit code 1.',
    }
    assert queue_exit.require_fresh(URL, "abc", infrastructure_runner("cancelled", jobs, logs)) is None


@pytest.mark.feature("merge-queue-infrastructure-requeue")
@pytest.mark.parametrize(
    "log",
    [
        None,
        "",
        "##[error]Process completed with exit code 1.",
        "##[error]The action 'Run tests' has timed out after 12 minutes.\nFAILED tests/test_rule.py::test_rule",
        "##[error]The runner has lost communication with the server.\nAssertionError: wrong",
        "##[error]The action 'Run tests' has timed out after 12 minutes.\n1 failed, 40 passed",
        "##[error]The action 'Run tests' has timed out after 12 minutes.\n##[error]Process completed with exit code 1.",
        "The action 'Run tests' has timed out after 12 minutes.",
        "##[error]The action 'Run tests' has timed out after 12 minutes.\nERROR collecting tests",
        "##[error]The action 'Run tests' has timed out after 12 minutes.\nFAILURES",
        "##[error]Process failed ##[error]The action 'Run tests' has timed out after 12 minutes.",
    ],
)
def test_unknown_or_assertion_failure_still_refuses_unchanged_head(log: str | None) -> None:
    jobs = [{"id": 7, "name": UNIT, "conclusion": "failure"}, gate_summary()]
    with pytest.raises(SwarmError):
        queue_exit.require_fresh(URL, "abc", infrastructure_runner("failure", jobs, {7: log}))


@pytest.mark.feature("merge-queue-infrastructure-requeue")
def test_timeout_does_not_hide_another_failed_job() -> None:
    jobs = [
        {"id": 7, "name": UNIT, "conclusion": "failure"},
        {"id": 8, "name": "lint", "conclusion": "failure"},
    ]
    logs = {7: "##[error]The action 'Run tests' has timed out after 12 minutes.", 8: "FAILED lint"}
    with pytest.raises(SwarmError):
        queue_exit.require_fresh(URL, "abc", infrastructure_runner("failure", jobs, logs))


@pytest.mark.feature("merge-queue-infrastructure-requeue")
@pytest.mark.parametrize(
    "jobs, logs",
    [
        ([{"name": UNIT, "conclusion": "failure"}], {}),
        (
            [{"id": 7, "name": UNIT, "conclusion": "failure"}, {"id": 8, "name": UNIT, "conclusion": "failure"}],
            {7: "##[error]The operation was canceled.", 8: "##[error]The operation was canceled."},
        ),
        ([{"id": 7, "name": UNIT, "conclusion": None}], {}),
        ([{"id": 7, "name": UNIT, "conclusion": "stale"}], {}),
        (
            [{"id": 8, "name": "unit-lost", "conclusion": "failure"}],
            {8: '{"rerun":[],"reason":"failed without a runner loss signature: unit (3.12, 1)"}'},
        ),
        ([gate_summary()], {}),
    ],
)
def test_incomplete_or_ambiguous_failed_jobs_refuse_requeue(jobs: list[dict[str, Any]], logs: dict[int, str]) -> None:
    with pytest.raises(SwarmError):
        queue_exit.require_fresh(URL, "abc", infrastructure_runner("failure", jobs, logs))


@pytest.mark.feature("merge-queue-infrastructure-requeue")
@pytest.mark.parametrize(
    "tail",
    [
        "##[error]Process completed with exit code 1.",
        "##[error]The operation was canceled.",
        '{"rerun":[],"reason":"failed without a runner loss signature: unit (3.12, 2)"}',
        '{"rerun":[],"reason":"failed without a runner loss signature: unit (3.12, 1)"}\nAssertionError: broken',
        '{"rerun":[],"reason":"failed without a runner loss signature: unit (3.12, 1)"}\n##[error]Bad credentials',
    ],
)
def test_unit_lost_requires_only_the_proven_underlying_timeout(tail: str) -> None:
    jobs = [{"id": 7, "name": UNIT, "conclusion": "failure"}, {"id": 8, "name": "unit-lost", "conclusion": "failure"}]
    logs = {7: "##[error]The action 'Run tests' has timed out after 12 minutes.", 8: tail}
    with pytest.raises(SwarmError):
        queue_exit.require_fresh(URL, "abc", infrastructure_runner("cancelled", jobs, logs))


@pytest.mark.feature("merge-queue-infrastructure-requeue")
@pytest.mark.parametrize("conclusion", ["failure", "cancelled"])
@pytest.mark.parametrize(
    "log",
    [
        None,
        "AssertionError: wrong",
        "FAILED tests/test_rule.py::test_rule",
        "1 failed, 40 passed",
        "##[error]Process completed with exit code 1.",
    ],
)
def test_executed_cancelled_jobs_cannot_hide_assertion_failures(conclusion: str, log: str | None) -> None:
    jobs = [
        {"id": 7, "name": UNIT, "conclusion": "failure"},
        {"id": 8, "name": "unit (3.12, 2)", "conclusion": "cancelled", "started_at": COMMITTED},
    ]
    logs = {7: "##[error]The action 'Run tests' has timed out after 12 minutes.", 8: log}
    with pytest.raises(SwarmError):
        queue_exit.require_fresh(URL, "abc", infrastructure_runner(conclusion, jobs, logs))


@pytest.mark.feature("merge-queue-infrastructure-requeue")
@pytest.mark.parametrize("started", [None, COMMITTED])
@pytest.mark.parametrize("log", ["all completed tests passed", "##[error]The operation was canceled."])
def test_cancelled_jobs_without_assertion_failures_allow_requeue(started: str | None, log: str) -> None:
    jobs = [{"id": 8, "name": UNIT, "conclusion": "cancelled", "started_at": started}, gate_summary()]
    logs = {8: log}
    assert queue_exit.require_fresh(URL, "abc", infrastructure_runner("cancelled", jobs, logs)) is None


@pytest.mark.feature("merge-queue-infrastructure-requeue")
def test_cancelled_job_without_execution_metadata_refuses_requeue() -> None:
    jobs = [{"id": 8, "name": UNIT, "conclusion": "cancelled"}]
    with pytest.raises(SwarmError):
        queue_exit.require_fresh(URL, "abc", infrastructure_runner("cancelled", jobs, {}))


@pytest.mark.feature("merge-queue-infrastructure-requeue")
@pytest.mark.parametrize("cap", [1, 2])
def test_infrastructure_recovery_requires_all_job_pages(monkeypatch: pytest.MonkeyPatch, cap: int) -> None:
    monkeypatch.setattr(queue_exit, "JOB_PAGES", cap)
    job = {"id": 7, "name": UNIT, "conclusion": "failure"}
    run = infrastructure_runner(
        "failure", [], {7: "##[error]The action 'Run tests' has timed out after 12 minutes."}, [[job], [gate_summary()]]
    )
    if cap == 1:
        with pytest.raises(SwarmError):
            queue_exit.require_fresh(URL, "abc", run)
    else:
        assert queue_exit.require_fresh(URL, "abc", run) is None


@pytest.mark.feature("merge-queue-infrastructure-requeue")
@pytest.mark.parametrize("conclusion", ["success", "neutral", "skipped"])
def test_clean_group_conclusions_allow_requeue_without_failure_reads(conclusion: str) -> None:
    assert queue_exit.require_fresh(URL, "abc", infrastructure_runner(conclusion, [], {})) is None


@pytest.mark.feature("merge-queue-infrastructure-requeue")
@pytest.mark.parametrize("conclusion", ["action_required", "stale"])
def test_unknown_group_conclusions_refuse_requeue(conclusion: str) -> None:
    jobs = [{"id": 7, "name": UNIT, "conclusion": "failure"}]
    logs = {7: "##[error]The action 'Run tests' has timed out after 12 minutes."}
    with pytest.raises(SwarmError):
        queue_exit.require_fresh(URL, "abc", infrastructure_runner(conclusion, jobs, logs))


@pytest.mark.feature("merge-queue-infrastructure-requeue")
def test_failed_log_read_cannot_use_partial_infrastructure_output() -> None:
    jobs = [{"id": 7, "name": UNIT, "conclusion": "failure"}]
    logs = {7: "##[error]The action 'Run tests' has timed out after 12 minutes."}
    with pytest.raises(SwarmError):
        queue_exit.require_fresh(URL, "abc", infrastructure_runner("failure", jobs, logs, code=1))


@pytest.mark.feature("merge-queue-infrastructure-requeue")
def test_unit_lost_refusal_must_name_a_unit_job() -> None:
    jobs = [{"id": 7, "name": "lint", "conclusion": "failure"}, {"id": 8, "name": "unit-lost", "conclusion": "failure"}]
    logs = {
        7: "##[error]The action 'Run lint' has timed out after 12 minutes.",
        8: '{"rerun":[],"reason":"failed without a runner loss signature: lint"}',
    }
    with pytest.raises(SwarmError):
        queue_exit.require_fresh(URL, "abc", infrastructure_runner("failure", jobs, logs))


@pytest.mark.feature("merge-queue-infrastructure-requeue")
def test_failure_log_reads_are_charged_to_the_active_caller(monkeypatch: pytest.MonkeyPatch) -> None:
    charged = []

    def charge(caller: str, endpoint: str, at: float) -> None:
        charged.append((caller, endpoint))

    monkeypatch.setattr(queue_exit.github_reads, "charge", charge)
    jobs = [{"id": 7, "name": UNIT, "conclusion": "failure"}]
    logs = {7: "##[error]The action 'Run tests' has timed out after 12 minutes."}
    with queue_exit.github_reads.calling("queue-recovery"):
        assert queue_exit.require_fresh(URL, "abc", infrastructure_runner("failure", jobs, logs)) is None
    assert ("queue-recovery", "repos/o/r/actions/jobs/7/logs") in charged


@pytest.fixture
def tokyo(monkeypatch):
    monkeypatch.setenv("TZ", "Asia/Tokyo")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def test_the_since_bound_is_utc_whatever_the_local_zone(tokyo):
    run = runner([])
    assert queue_exit.own_failures(URL, SINCE, run) == []
    assert run.calls == [["gh", "api", PATH.format(page=1)]]


def test_cancelled_and_passed_own_runs_are_no_failure():
    run = runner(
        [run_of(7, "cancelled"), run_of(7, "success", run_id=2), run_of(8, None, run_id=3)],
        jobs={1: [["success", "cancelled", "skipped", None]]},
    )
    assert queue_exit.own_failures(URL, SINCE, run) == []
    assert run.calls == [["gh", "api", PATH.format(page=1)], ["gh", "api", jobs_path(1)]]


@pytest.mark.parametrize("conclusion", ["failure", "timed_out", "startup_failure"])
def test_a_cancelled_own_run_with_a_failed_job_is_the_entrys_own_failure(conclusion):
    run = runner([run_of(7, "cancelled", run_id=5)], jobs={5: [["success", conclusion, "cancelled"]]})
    assert queue_exit.own_failures(URL, SINCE, run) == ["Tests https://github.com/o/r/actions/runs/5"]


@pytest.mark.feature("merge-queue-cancel-skips-gate-summary")
@pytest.mark.parametrize("conclusion", ["failure", "timed_out", "startup_failure"])
def test_a_cancelled_own_run_whose_only_failed_job_is_the_queue_gate_summary_is_no_failure(conclusion: str) -> None:
    jobs = {5: [["cancelled", "skipped", "success", gate_summary(conclusion)]]}
    run = runner([run_of(7, "cancelled", run_id=5)], jobs=jobs)
    assert queue_exit.own_failures(URL, SINCE, run) == []
    assert run.calls[-1] == ["gh", "api", jobs_path(5)]


@pytest.mark.feature("merge-queue-cancel-skips-gate-summary")
@pytest.mark.parametrize("conclusion", ["failure", "timed_out", "startup_failure"])
def test_a_cancelled_own_run_with_a_failed_unit_shard_and_summary_is_a_failure(conclusion: str) -> None:
    run = runner([run_of(7, "cancelled", run_id=5)], jobs={5: [["cancelled", conclusion, gate_summary()]]})
    assert queue_exit.own_failures(URL, SINCE, run) == ["Tests https://github.com/o/r/actions/runs/5"]


def test_every_job_page_of_a_cancelled_run_is_read():
    run = runner([run_of(7, "cancelled", run_id=5)], jobs={5: [["success"] * 100, ["failure"]]})
    assert queue_exit.own_failures(URL, SINCE, run) == ["Tests https://github.com/o/r/actions/runs/5"]
    assert run.calls[-1] == ["gh", "api", jobs_path(5, page=2)]


def test_a_cancelled_run_whose_jobs_cannot_all_be_listed_is_a_failure():
    pages = [["success"] * 100] * queue_exit.JOB_PAGES + [["success"]]
    run = runner([run_of(7, "cancelled", run_id=5)], jobs={5: pages})
    assert queue_exit.own_failures(URL, SINCE, run) == ["Tests https://github.com/o/r/actions/runs/5"]
    assert run.calls[-1] == ["gh", "api", jobs_path(5, page=queue_exit.JOB_PAGES)]


def test_jobs_of_other_pull_requests_runs_are_not_read():
    run = runner([run_of(8, "cancelled", run_id=5)], jobs={5: [["failure"]]})
    assert queue_exit.own_failures(URL, SINCE, run) == []
    assert run.calls == [["gh", "api", PATH.format(page=1)]]


def test_an_own_run_still_running_holds_the_answer():
    run = runner([run_of(7, "cancelled"), run_of(7, None, run_id=3)])
    with pytest.raises(SwarmError, match="still running: https://github.com/o/r/actions/runs/3$"):
        queue_exit.own_failures(URL, SINCE, run)


def test_every_running_own_run_is_named():
    run = runner([run_of(7, None, run_id=3), run_of(7, None, run_id=4)])
    with pytest.raises(
        SwarmError, match="still running: https://github.com/o/r/actions/runs/3, https://github.com/o/r/actions/runs/4$"
    ):
        queue_exit.own_failures(URL, SINCE, run)


@pytest.mark.parametrize("conclusion", ["failure", "timed_out", "startup_failure"])
def test_a_failed_own_run_is_named(conclusion):
    run = runner([run_of(7, "cancelled"), run_of(7, conclusion, run_id=2)])
    assert queue_exit.own_failures(URL, SINCE, run) == ["Tests https://github.com/o/r/actions/runs/2"]


def test_failures_of_other_pull_requests_and_branches_are_ignored():
    other = run_of(8, "failure", run_id=2)
    prefixed = run_of(70, "failure", run_id=3)
    stray = {**run_of(7, "failure", run_id=4), "head_branch": "dev"}
    assert queue_exit.own_failures(URL, SINCE, runner([other, prefixed, stray])) == []


def test_every_page_is_read():
    run = runner([run_of(8, "success")] * 100, [run_of(7, "failure", run_id=2)])
    assert queue_exit.own_failures(URL, SINCE, run) == ["Tests https://github.com/o/r/actions/runs/2"]
    assert run.calls[1] == ["gh", "api", PATH.format(page=2)]


def test_the_last_capped_page_is_read():
    pages = [[run_of(8, "success")] * 100] * (queue_exit.PAGES - 1) + [[run_of(7, "failure", run_id=2)]]
    run = runner(*pages)
    assert queue_exit.own_failures(URL, SINCE, run) == ["Tests https://github.com/o/r/actions/runs/2"]
    assert run.calls[-1] == ["gh", "api", PATH.format(page=queue_exit.PAGES)]


def test_a_listing_that_stops_short_is_unknown():
    assert queue_exit.own_failures(URL, SINCE, runner([run_of(7, "cancelled")], [], total=5)) is None


def test_a_listing_past_the_page_cap_is_unknown():
    pages = [[run_of(8, "success")] * 100] * queue_exit.PAGES
    assert queue_exit.own_failures(URL, SINCE, runner(*pages, total=100 * queue_exit.PAGES + 1)) is None


def test_an_api_failure_raises():
    with pytest.raises(SwarmError, match="boom"):
        queue_exit.own_failures(URL, SINCE, runner([], code=1))


def test_a_head_with_no_group_run_since_it_landed_may_queue():
    run = runner([run_of(8, "failure"), run_of(7, None, run_id=2)])
    assert queue_exit.require_fresh(URL, "abc", run) is None
    assert run.calls == [["gh", "api", "repos/o/r/commits/abc"], ["gh", "api", FRESH]]


def test_a_head_whose_last_group_had_a_failed_job_is_refused_naming_the_run():
    older = run_of(7, "success", run_id=1, group="g0", created="2026-10-20T08:30:00Z")
    last = run_of(7, "cancelled", run_id=5, group="g1")
    other = run_of(7, "failure", name="Proofs", run_id=6, group="g1")
    run = runner([older, last, other], jobs={5: [["success", "failure"]]})
    with pytest.raises(SwarmError) as refused:
        queue_exit.require_fresh(URL, "abc", run)
    assert str(refused.value) == (
        "head abc failed its last merge group run (Tests https://github.com/o/r/actions/runs/5, "
        "Proofs https://github.com/o/r/actions/runs/6); push a new commit before queueing again"
    )
    assert ["gh", "api", jobs_path(5)] in run.calls


@pytest.mark.feature("merge-queue-cancel-skips-gate-summary")
def test_a_head_whose_last_group_was_cancelled_with_only_the_queue_gate_summary_failed_may_queue() -> None:
    last = run_of(7, "cancelled", run_id=5, group="g1")
    run = runner([last], jobs={5: [["cancelled", "skipped", "success", gate_summary()]]})
    assert queue_exit.require_fresh(URL, "abc", run) is None
    assert ["gh", "api", jobs_path(5)] in run.calls


@pytest.mark.feature("merge-queue-cancel-skips-gate-summary")
def test_a_head_whose_cancelled_last_group_had_a_failed_unit_shard_is_still_refused() -> None:
    last = run_of(7, "cancelled", run_id=5, group="g1")
    run = runner([last], jobs={5: [["cancelled", "failure", gate_summary()]]})
    with pytest.raises(
        SwarmError, match=r"failed its last merge group run \(Tests https://github.com/o/r/actions/runs/5\)"
    ):
        queue_exit.require_fresh(URL, "abc", run)


@pytest.mark.feature("merge-queue-cancel-skips-gate-summary")
def test_queue_exit_skips_the_job_name_the_tests_workflow_gives_gate_required_on_merge_groups() -> None:
    workflow = yaml.safe_load((Path(__file__).resolve().parents[2] / ".github/workflows/test.yml").read_text())
    assert (
        f"github.event_name == 'merge_group' && '{queue_exit.SUMMARY}' ||" in workflow["jobs"]["gate-required"]["name"]
    )


def test_an_older_failed_group_does_not_refuse_a_clean_last_group():
    older = run_of(7, "failure", run_id=1, group="g0", created="2026-10-20T08:30:00Z")
    last = run_of(7, "cancelled", run_id=5, group="g1")
    run = runner([last, older], jobs={5: [["cancelled", "success"]]})
    assert queue_exit.require_fresh(URL, "abc", run) is None


def test_a_running_last_group_does_not_refuse_for_an_older_failed_group():
    failed = run_of(7, "failure", run_id=1, group="g0", created="2026-10-20T08:30:00Z")
    running = run_of(7, None, run_id=2, group="g1")
    assert queue_exit.require_fresh(URL, "abc", runner([failed, running])) is None


def test_a_failed_run_of_a_partly_running_last_group_refuses():
    failed = run_of(7, "failure", run_id=1, group="g1", created="2026-10-20T08:30:00Z")
    running = run_of(7, None, name="Proofs", run_id=2, group="g1")
    with pytest.raises(SwarmError, match=r"\(Tests https://github.com/o/r/actions/runs/1\)"):
        queue_exit.require_fresh(URL, "abc", runner([failed, running]))


def test_another_pull_requests_failed_group_does_not_refuse():
    assert queue_exit.require_fresh(URL, "abc", runner([run_of(8, "failure", run_id=5)])) is None


def test_an_incomplete_listing_refuses_the_queue():
    with pytest.raises(SwarmError, match="could not list every merge group run since head abc landed"):
        queue_exit.require_fresh(URL, "abc", runner([run_of(7, "success")], [], total=5))


STALE_RUN = Path(__file__).parents[1] / "fixtures" / "queue_exit" / "stale_group_47892379340.json"
GATE = "Gate — Required"
STALE = "##[error]queue group is no longer current"
EXITED = "##[error]Process completed with exit code 1."
CANCELED = "##[error]The operation was canceled."


def stale_group() -> tuple[list[dict[str, Any]], dict[int, str | None]]:
    recorded = json.loads(STALE_RUN.read_text())
    return recorded["jobs"], {int(job_id): log for job_id, log in recorded["logs"].items()}


@pytest.mark.feature("merge-queue-stale-group-requeue")
def test_the_recorded_stale_group_cancel_lets_the_unchanged_head_queue() -> None:
    jobs, logs = stale_group()
    assert queue_exit.require_fresh(URL, "abc", infrastructure_runner("cancelled", jobs, logs)) is None


@pytest.mark.feature("merge-queue-stale-group-requeue")
def test_a_unit_assertion_failure_in_the_stale_group_still_refuses() -> None:
    jobs, logs = stale_group()
    unit = next(job for job in jobs if job["name"] == "unit (3.12, 3)")
    unit["conclusion"] = "failure"
    logs[unit["id"]] = "FAILED tests/test_x.py::test_y - AssertionError\n##[error]Process completed with exit code 1."
    with pytest.raises(SwarmError, match="push a new commit before queueing again"):
        queue_exit.require_fresh(URL, "abc", infrastructure_runner("cancelled", jobs, logs))


@pytest.mark.feature("merge-queue-stale-group-requeue")
@pytest.mark.parametrize(
    "errors", [[STALE], [STALE, EXITED], [STALE, CANCELED], [STALE, EXITED, CANCELED]], ids=["1", "2", "3", "4"]
)
def test_a_gate_required_stale_group_cancel_is_infrastructure(errors: list[str]) -> None:
    jobs = [{"id": 8, "name": GATE, "conclusion": "cancelled", "started_at": COMMITTED}, gate_summary()]
    run = infrastructure_runner(
        "cancelled", jobs, {8: "Queue verification made 1 GitHub API calls\n" + "\n".join(errors)}
    )
    assert queue_exit.require_fresh(URL, "abc", run) is None


@pytest.mark.feature("merge-queue-stale-group-requeue")
@pytest.mark.parametrize(
    ("name", "log"),
    [
        (GATE, f"{STALE}\n##[error]Process completed with exit code 2."),
        (GATE, f"{STALE}\n{EXITED}\n{CANCELED}\n{CANCELED}"),
        (GATE, f"{EXITED}\n{STALE}"),
        (GATE, f"{STALE}\nAssertionError: boom\n{EXITED}"),
        (GATE, f"##[error]the queue group is no longer current\n{EXITED}"),
        (UNIT, f"{STALE}\n{EXITED}"),
    ],
    ids=["other-error", "repeated", "reordered", "assertion", "prefixed", "not-the-gate"],
)
def test_a_stale_group_line_beside_any_other_evidence_still_refuses(name: str, log: str) -> None:
    jobs = [{"id": 8, "name": name, "conclusion": "cancelled", "started_at": COMMITTED}, gate_summary()]
    with pytest.raises(SwarmError, match="push a new commit before queueing again"):
        queue_exit.require_fresh(URL, "abc", infrastructure_runner("cancelled", jobs, {8: log}))


@pytest.mark.feature("merge-queue-stale-group-requeue")
def test_a_cancelled_job_that_completed_before_it_started_is_not_read() -> None:
    never = {
        "id": 9,
        "name": "Promotion ready",
        "conclusion": "cancelled",
        "started_at": "2026-12-07T19:26:32Z",
        "completed_at": "2026-12-07T19:26:31Z",
    }
    assert queue_exit.require_fresh(URL, "abc", infrastructure_runner("cancelled", [never, gate_summary()], {})) is None


@pytest.mark.feature("merge-queue-stale-group-requeue")
@pytest.mark.parametrize("completed", ["2026-12-07T19:26:32Z", "2026-12-07T19:27:43Z"], ids=["same-second", "later"])
def test_a_stale_group_whose_cancelled_job_never_got_a_runner_lets_the_unchanged_head_queue(completed: str) -> None:
    jobs, logs = stale_group()
    ready = next(job for job in jobs if job["name"] == "Promotion ready")
    ready.update(completed_at=completed, runner_id=0, steps=[])
    assert queue_exit.require_fresh(URL, "abc", infrastructure_runner("cancelled", jobs, logs)) is None


@pytest.mark.feature("merge-queue-stale-group-requeue")
@pytest.mark.parametrize(
    "seen",
    [
        {"runner_id": 1425775, "steps": []},
        {"runner_id": 0, "steps": [{"name": "Set up job", "conclusion": "success"}]},
        {"runner_id": 0},
        {"steps": []},
    ],
    ids=["runner", "steps", "steps-unknown", "runner-unknown"],
)
def test_a_stale_group_whose_cancelled_job_may_have_run_without_a_log_still_refuses(seen: dict[str, Any]) -> None:
    jobs, logs = stale_group()
    ready = next(job for job in jobs if job["name"] == "Promotion ready")
    ready.update(completed_at=ready["started_at"], **seen)
    with pytest.raises(SwarmError, match="push a new commit before queueing again"):
        queue_exit.require_fresh(URL, "abc", infrastructure_runner("cancelled", jobs, logs))


@pytest.mark.feature("merge-queue-stale-group-requeue")
@pytest.mark.parametrize("completed", ["2026-12-07T19:26:32Z", "2026-12-07T19:26:33Z", None])
def test_a_cancelled_job_that_ran_without_a_readable_log_still_refuses(completed: str | None) -> None:
    job = {"id": 9, "name": "Promotion ready", "conclusion": "cancelled", "started_at": "2026-12-07T19:26:32Z"}
    if completed:
        job["completed_at"] = completed
    with pytest.raises(SwarmError, match="push a new commit before queueing again"):
        queue_exit.require_fresh(URL, "abc", infrastructure_runner("cancelled", [job, gate_summary()], {}))


@pytest.mark.feature("merge-queue-spares-obsolete-and-requeued-unit-legs")
def test_a_leg_cancelled_for_an_obsolete_group_keeps_the_pull_request_requeueable() -> None:
    jobs: list[dict[str, Any]] = [{"id": 7, "name": UNIT, "conclusion": "cancelled", "started_at": COMMITTED}]
    jobs.append(gate_summary())
    logs: dict[int, str | None] = {7: "##[error]The operation was canceled."}
    queue_exit.require_fresh(URL, "abc", infrastructure_runner("cancelled", jobs, logs))


TIMED_OUT_RUN = Path(__file__).parent / "fixtures" / "queue_exit" / "checks_timed_out_49033551325.json"
RECORDED_URL = "https://github.com/o/r/pull/15819"
RECORDED_RUN = 49033551325
REMOVAL_QUERY = (
    "query($url: URI!) { resource(url: $url) { ... on PullRequest {"
    " timelineItems(last: 1, itemTypes: [REMOVED_FROM_MERGE_QUEUE_EVENT]) {"
    " nodes { ... on RemovedFromMergeQueueEvent { createdAt reason } } } } } }"
)
REMOVAL_READ = ["gh", "api", "graphql", "-f", f"query={REMOVAL_QUERY}", "-f", f"url={RECORDED_URL}"]
REFUSED = "push a new commit before queueing again"


def timed_out_group() -> dict[str, Any]:
    return json.loads(TIMED_OUT_RUN.read_text())


def timeline(*nodes: dict[str, Any]) -> dict[str, Any]:
    return {"data": {"resource": {"timelineItems": {"nodes": list(nodes)}}}}


def removal_runner(
    recorded: dict[str, Any],
    removal: dict[str, Any] | None,
    conclusion: str = "cancelled",
    pages: list[list[dict[str, Any]]] | None = None,
    later: list[dict[str, Any]] | None = None,
) -> tuple[Callable[..., subprocess.CompletedProcess[str]], list[list[str]]]:
    url = f"https://github.com/o/r/actions/runs/{RECORDED_RUN}"
    group = {**recorded["run"], "conclusion": conclusion, "html_url": url}
    base = runner([group, *(later or [])], jobs={RECORDED_RUN: pages if pages is not None else [recorded["jobs"]]})
    calls: list[list[str]] = base.calls

    def run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if command[2] == "graphql":
            calls.append(command)
            if removal is None:
                return subprocess.CompletedProcess(command, 1, "", "could not resolve to a pull request")
            return subprocess.CompletedProcess(command, 0, json.dumps(removal), "")
        if command[2].endswith("/logs"):
            calls.append(command)
            return subprocess.CompletedProcess(command, 1, "", "missing log")
        return base(command, **kwargs)

    return run, calls


def refused(run: Callable[..., subprocess.CompletedProcess[str]]) -> None:
    with pytest.raises(SwarmError, match=REFUSED):
        queue_exit.require_fresh(RECORDED_URL, "abc", run)


@pytest.mark.feature("merge-queue-checks-timed-out-requeue")
@pytest.mark.parametrize("summary", ["failure", "timed_out", "startup_failure"])
@pytest.mark.parametrize("split", [None, 41], ids=["one-page", "two-pages"])
def test_the_recorded_checks_timed_out_group_lets_the_unchanged_head_queue(summary: str, split: int | None) -> None:
    recorded = timed_out_group()
    next(job for job in recorded["jobs"] if job["name"] == "Queue gate summary")["conclusion"] = summary
    pages = None if split is None else [recorded["jobs"][:split], recorded["jobs"][split:]]
    run, calls = removal_runner(recorded, timeline(recorded["removal"]), pages=pages)
    assert queue_exit.require_fresh(RECORDED_URL, "abc", run) is None
    assert REMOVAL_READ in calls
    assert ["gh", "api", jobs_path(RECORDED_RUN)] in calls
    assert not [call for call in calls if call[2].endswith("/logs")]


@pytest.mark.feature("merge-queue-checks-timed-out-requeue")
@pytest.mark.parametrize("conclusion", ["failure", "timed_out", "startup_failure"])
def test_a_failed_job_in_the_timed_out_group_still_refuses(conclusion: str) -> None:
    recorded = timed_out_group()
    next(job for job in recorded["jobs"] if job["name"] == "unit (3.12, 3)")["conclusion"] = conclusion
    refused(removal_runner(recorded, timeline(recorded["removal"]))[0])


@pytest.mark.feature("merge-queue-checks-timed-out-requeue")
@pytest.mark.parametrize("reason", ["failed_checks", "manual", "merge_conflict", ""])
def test_another_removal_reason_still_refuses(reason: str) -> None:
    recorded = timed_out_group()
    refused(removal_runner(recorded, timeline({**recorded["removal"], "reason": reason}))[0])


@pytest.mark.feature("merge-queue-checks-timed-out-requeue")
@pytest.mark.parametrize("created", ["2026-12-12T22:19:02Z", "2026-12-12T22:19:01Z"])
def test_a_removal_no_newer_than_the_group_run_still_refuses(created: str) -> None:
    recorded = timed_out_group()
    refused(removal_runner(recorded, timeline({**recorded["removal"], "createdAt": created}))[0])


@pytest.mark.feature("merge-queue-checks-timed-out-requeue")
def test_a_removal_before_the_newest_run_of_the_group_still_refuses() -> None:
    recorded = timed_out_group()
    newer = {
        **recorded["run"],
        "id": RECORDED_RUN + 1,
        "name": "Semgrep",
        "conclusion": "success",
        "created_at": "2026-12-12T23:10:00Z",
        "html_url": f"https://github.com/o/r/actions/runs/{RECORDED_RUN + 1}",
    }
    refused(removal_runner(recorded, timeline(recorded["removal"]), later=[newer])[0])


@pytest.mark.feature("merge-queue-checks-timed-out-requeue")
@pytest.mark.parametrize(
    "removal",
    [
        None,
        {"errors": [{"message": "boom"}]},
        {"data": {"resource": None}},
        timeline(),
        timeline({"createdAt": "2026-12-12T23:04:17Z"}),
    ],
    ids=["gh-failure", "graphql-errors", "no-resource", "no-removal", "no-reason"],
)
def test_an_unreadable_removal_still_refuses(removal: dict[str, Any] | None) -> None:
    refused(removal_runner(timed_out_group(), removal)[0])


@pytest.mark.feature("merge-queue-checks-timed-out-requeue")
def test_incomplete_job_pages_in_the_timed_out_group_still_refuse() -> None:
    recorded = timed_out_group()
    pages = [recorded["jobs"][:40], [], recorded["jobs"][40:]]
    refused(removal_runner(recorded, timeline(recorded["removal"]), pages=pages)[0])


@pytest.mark.feature("merge-queue-checks-timed-out-requeue")
def test_an_empty_job_listing_in_the_timed_out_group_still_refuses() -> None:
    recorded = timed_out_group()
    refused(removal_runner(recorded, timeline(recorded["removal"]), pages=[[]])[0])


@pytest.mark.feature("merge-queue-checks-timed-out-requeue")
@pytest.mark.parametrize("conclusion", ["action_required", "stale", None])
def test_an_unknown_job_conclusion_in_the_timed_out_group_still_refuses(conclusion: str | None) -> None:
    recorded = timed_out_group()
    next(job for job in recorded["jobs"] if job["name"] == "lint")["conclusion"] = conclusion
    refused(removal_runner(recorded, timeline(recorded["removal"]))[0])


@pytest.mark.feature("merge-queue-checks-timed-out-requeue")
def test_a_cancelled_job_without_a_start_in_the_timed_out_group_still_refuses() -> None:
    recorded = timed_out_group()
    del next(job for job in recorded["jobs"] if job["name"] == "Promotion ready")["started_at"]
    refused(removal_runner(recorded, timeline(recorded["removal"]))[0])


@pytest.mark.feature("merge-queue-checks-timed-out-requeue")
def test_a_timed_out_removal_after_a_failed_group_run_still_refuses_without_reading_it() -> None:
    recorded = timed_out_group()
    run, calls = removal_runner(recorded, timeline(recorded["removal"]), conclusion="failure")
    refused(run)
    assert REMOVAL_READ not in calls
