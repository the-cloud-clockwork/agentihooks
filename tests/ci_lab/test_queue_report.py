import subprocess
import threading
from collections.abc import Callable
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

from scripts.ci_lab import shadow, shadow_report

HEAD = "a" * 40
REPO = "owner/repo"
APP = "lab-app"
SOURCES = shadow.Sources(frozenset(), APP)


def action(conclusion: str = "success", run_id: int = 91, attempt: int = 2) -> dict[str, Any]:
    return {
        "id": run_id * 100 + attempt,
        "name": "unit (3.12, 1)",
        "run_id": run_id,
        "run_attempt": attempt,
        "status": "completed",
        "conclusion": conclusion,
        "completed_at": "2026-12-02T10:10:00Z",
        "app": {"slug": "github-actions"},
    }


def grade(check_id: int, tier: str, conclusion: str | None = "success") -> dict[str, Any]:
    return {
        "id": check_id,
        "name": "lab-shadow/unit",
        "external_id": f"grade-v1-{tier}-{check_id}",
        "status": "completed" if conclusion is not None else "in_progress",
        "conclusion": conclusion,
        "completed_at": "2026-12-02T10:05:00Z" if conclusion is not None else None,
        "app": {"slug": APP},
        "output": {"title": f"{tier} grade completed"},
    }


def collect(
    lab_checks: list[dict[str, Any]],
    selected_jobs: list[dict[str, Any]] | None = None,
    other_actions: list[dict[str, Any]] | None = None,
) -> tuple[list[shadow_report.Head], list[str]]:
    calls: list[str] = []
    jobs = [action()] if selected_jobs is None else selected_jobs

    def fetch(path: str) -> dict[str, Any]:
        calls.append(path)
        if "/workflows/test.yml/runs?" in path:
            return {
                "workflow_runs": [
                    {"head_sha": HEAD, "id": 91, "run_attempt": 2},
                    {"head_sha": HEAD, "id": 89, "run_attempt": 1},
                ]
            }
        if "/actions/runs/91/attempts/2/jobs?" in path:
            return {"jobs": [{key: value for key, value in job.items() if key != "app"} for job in jobs]}
        if "/check-runs?" in path:
            return {"check_runs": [*jobs, *(other_actions or []), *lab_checks]}
        raise AssertionError(path)

    return shadow_report.collect(fetch, REPO, "merge_group", "tests", SOURCES, 1), calls


@pytest.mark.feature("lab-queue-report-event-scope")
@pytest.mark.parametrize(
    ("queue", "promotion", "expected", "mismatches"),
    [("failure", "success", "fail", 1), ("success", "failure", "pass", 0)],
)
def test_queue_report_filters_events_before_choosing_the_newest_lab_grade(
    queue: str, promotion: str, expected: str, mismatches: int
) -> None:
    heads, calls = collect([grade(20, "queue", queue), grade(30, "promotion", promotion)])
    assert len(heads) == 1
    assert heads[0].lab is not None
    assert heads[0].lab.outcome == expected
    assert shadow_report.tally(heads).mismatches == mismatches
    assert any("filter=all" in path for path in calls)
    report = shadow_report.render("tests", "merge_group", heads, shadow_report.rule(1, "merge_group"))
    assert ("mismatch" in report.splitlines()[2]) is bool(mismatches)
    assert report.endswith("rule fails\n" if mismatches else "rule holds\n")


@pytest.mark.feature("lab-queue-report-event-scope")
def test_promotion_alone_cannot_supply_a_queue_verdict() -> None:
    heads, _ = collect([grade(30, "promotion")])
    assert heads[0].lab is None
    assert shadow_report.tally(heads).present == 0


@pytest.mark.feature("lab-queue-report-event-scope")
@pytest.mark.parametrize("conclusion", ["failure", "success", None, "cancelled"])
def test_the_newest_queue_grade_wins_with_no_fallback_to_an_older_verdict(conclusion: str | None) -> None:
    heads, _ = collect([grade(40, "queue", conclusion), grade(20, "queue"), grade(50, "promotion")])
    found = heads[0].lab
    if conclusion in (None, "cancelled"):
        assert found is None
    else:
        assert found is not None
        assert found.outcome == ("pass" if conclusion == "success" else "fail")


@pytest.mark.feature("lab-queue-report-event-scope")
def test_actions_are_read_from_the_selected_run_and_attempt() -> None:
    heads, calls = collect(
        [grade(20, "queue")],
        other_actions=[action("failure", run_id=91, attempt=1), action("failure", run_id=99, attempt=1)],
    )
    assert heads[0].actions.outcome == "pass"
    assert getattr(heads[0], "run_id", None) == 91
    assert getattr(heads[0], "run_attempt", None) == 2
    assert f"repos/{REPO}/actions/runs/91/attempts/2/jobs?per_page=50&page=1" in calls
    assert getattr(heads[0], "lab_check_id", None) == 20
    assert getattr(heads[0], "lab_grade", None) == "grade-v1-queue-20"
    report = shadow_report.render("tests", "merge_group", heads, shadow_report.rule(1, "merge_group"))
    assert f"source {HEAD} actions run 91 attempt 2 lab check 20 grade grade-v1-queue-20" in report


@pytest.mark.feature("lab-queue-report-event-scope")
def test_a_failed_or_cancelled_selected_attempt_is_never_replaced_by_another_event() -> None:
    heads, _ = collect([grade(20, "queue")], [action("failure")], [action("success", run_id=99)])
    assert heads[0].actions.outcome == "fail"
    assert shadow_report.tally(heads).mismatches == 1
    heads, _ = collect([grade(20, "queue")], [action("cancelled")], [action("success", run_id=99)])
    assert heads == []


@pytest.mark.feature("lab-queue-report-event-scope")
def test_the_public_head_iterator_still_returns_distinct_sha_strings() -> None:
    def fetch(path: str) -> dict[str, Any]:
        assert "event=merge_group&status=completed" in path
        return {"workflow_runs": [{"head_sha": HEAD}, {"head_sha": HEAD}, {"head_sha": "b" * 40}]}

    assert list(shadow_report.heads_of(fetch, REPO, "merge_group")) == [HEAD, "b" * 40]


@pytest.mark.feature("lab-queue-report-event-scope")
def test_authoritative_checks_cannot_replace_shadow_queue_provenance() -> None:
    authoritative = {**grade(30, "queue"), "name": "lab/unit"}
    heads, _ = collect([grade(20, "queue", "failure"), authoritative])
    assert heads[0].lab is not None
    assert heads[0].lab.outcome == "fail"
    assert heads[0].lab_check_id == 20
    assert heads[0].lab_grade == "grade-v1-queue-20"
    heads, _ = collect([authoritative])
    assert heads[0].lab is None
    assert heads[0].lab_check_id is None
    assert heads[0].lab_grade == ""


@pytest.mark.feature("lab-queue-report-event-scope")
def test_missing_lab_grade_identity_stays_missing_in_the_provenance() -> None:
    posted = grade(20, "queue")
    del posted["external_id"]
    heads, _ = collect([posted])
    assert heads[0].lab is not None
    assert heads[0].lab_check_id == 20
    assert heads[0].lab_grade == ""
    report = shadow_report.render("tests", "merge_group", heads, shadow_report.rule(1, "merge_group"))
    assert f"source {HEAD} actions run 91 attempt 2 lab check 20 grade missing" in report


SHARD_JOBS = f"repos/{REPO}/actions/runs/91/attempts/2/jobs"


def collect_shards(
    readable: int, error: subprocess.SubprocessError | None = None
) -> tuple[list[shadow_report.Head], list[str]]:
    """Collect one run of 102 unit shards whose last one failed, from a GitHub that raises error for a page of more
    than readable jobs, and return the heads with the job pages asked for."""
    asked: list[str] = []
    jobs = [{**action(), "name": f"unit (3.12, {index})"} for index in range(1, 103)]
    jobs[-1]["conclusion"] = "failure"

    def fetch(path: str) -> dict[str, Any]:
        if "/workflows/test.yml/runs?" in path:
            return {"workflow_runs": [{"head_sha": HEAD, "id": 91, "run_attempt": 2}]}
        if "/check-runs?" in path:
            assert "filter=all&per_page=100&page=1" in path
            return {"check_runs": [grade(20, "queue", "failure")]}
        asked.append(path)
        query = parse_qs(urlsplit(path).query)
        size = int(query["per_page"][0])
        if error is not None and size > readable:
            raise error
        page = int(query["page"][0])
        return {"jobs": jobs[(page - 1) * size : page * size]}

    return shadow_report.collect(fetch, REPO, "merge_group", "tests", SOURCES, 1), asked


def assert_final_shard_counts(heads: list[shadow_report.Head]) -> None:
    assert len(heads) == 1
    assert heads[0].actions.outcome == "fail"
    assert heads[0].lab is not None
    assert heads[0].lab.outcome == "fail"
    assert shadow_report.tally(heads).mismatches == 0


@pytest.mark.feature("lab-queue-report-event-scope")

def test_attempt_jobs_use_pages_of_fifty_and_keep_the_final_shard_beyond_one_hundred() -> None:
    heads, asked = collect_shards(readable=50)
    assert_final_shard_counts(heads)
    assert asked == [f"{SHARD_JOBS}?per_page=50&page={page}" for page in range(1, 4)]


@pytest.mark.feature("lab-queue-report-event-scope")
@pytest.mark.parametrize(
    "error",
    [
        subprocess.CalledProcessError(1, ["gh", "api"], stderr="gh: Server Error (HTTP 502)"),
        subprocess.TimeoutExpired(["gh", "api"], 30.0),
    ],
    ids=["server-error", "timeout"],
)
def test_attempt_jobs_github_cannot_list_fifty_at_a_time_are_read_ten_at_a_time(
    error: subprocess.SubprocessError,
) -> None:
    heads, asked = collect_shards(readable=25, error=error)
    assert_final_shard_counts(heads)
    small = [f"{SHARD_JOBS}?per_page=10&page={page}" for page in range(1, 12)]
    assert asked == [f"{SHARD_JOBS}?per_page=50&page=1", *small]


def collect_window(
    count: int, cancelled: int | None = None, reading: Callable[[int], None] = lambda run: None
) -> tuple[list[shadow_report.Head], set[int]]:
    """Collect a window of count heads from six runs, newest first, and return it with the runs whose jobs were read."""
    read: set[int] = set()

    def fetch(path: str) -> dict[str, Any]:
        if "/workflows/test.yml/runs?" in path:
            return {"workflow_runs": [{"head_sha": f"{run}" * 40, "id": run, "run_attempt": 1} for run in range(1, 7)]}
        if "/check-runs?" in path:
            return {"check_runs": [grade(20, "queue")]}
        run = int(path.split("/actions/runs/")[1].split("/")[0])
        read.add(run)
        reading(run)
        return {"jobs": [action("cancelled" if run == cancelled else "success", run_id=run, attempt=1)]}

    return shadow_report.collect(fetch, REPO, "merge_group", "tests", SOURCES, count), read


@pytest.mark.feature("lab-queue-report-event-scope")
def test_four_runs_are_read_at_once_and_reported_newest_first() -> None:
    together = threading.Barrier(4)
    oldest_read = threading.Event()

    def reading(run: int) -> None:
        together.wait(timeout=10)
        if run == 4:
            oldest_read.set()
        assert oldest_read.wait(timeout=10)

    heads, read = collect_window(4, reading=reading)
    assert [found.run_id for found in heads] == [1, 2, 3, 4]
    assert read == {1, 2, 3, 4}


@pytest.mark.feature("lab-queue-report-event-scope")
def test_a_run_that_leaves_the_window_is_replaced_by_the_next_older_run_and_no_other_run_is_read() -> None:
    heads, read = collect_window(3, cancelled=2)
    assert [found.run_id for found in heads] == [1, 3, 4]
    assert read == {1, 2, 3, 4}
    heads, read = collect_window(9, cancelled=2)
    assert [found.run_id for found in heads] == [1, 3, 4, 5, 6]
    assert read == {1, 2, 3, 4, 5, 6}
