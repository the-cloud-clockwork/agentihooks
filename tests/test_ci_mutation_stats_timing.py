from typing import Any

import pytest

from scripts.ci_budget.mutation_stats import summarize

pytestmark = pytest.mark.feature("mutation-stats-timing-report")


def job(identity: int, wall: int = 120, route: str = "matrix", attempt: int = 1) -> dict[str, Any]:
    collect = (
        "Collect one stats part for every mutation shard"
        if route == "matrix"
        else "Collect every stats part as a parallel process"
    )
    return {
        "id": identity,
        "run_id": 10,
        "run_attempt": attempt,
        "name": f"mutation-stats ({identity})" if route == "matrix" else "mutation-plan",
        "conclusion": "success",
        "status": "completed",
        "created_at": "2026-12-03T00:00:00Z",
        "started_at": "2026-12-03T00:01:00Z",
        "completed_at": f"2026-12-03T00:{1 + wall // 60:02d}:{wall % 60:02d}Z",
        "labels": ["anton-oss-batch"],
        "steps": [
            {
                "name": "Install dependencies",
                "conclusion": "success",
                "started_at": "2026-12-03T00:01:00Z",
                "completed_at": "2026-12-03T00:01:10Z",
            },
            {
                "name": collect,
                "conclusion": "success",
                "started_at": "2026-12-03T00:01:10Z",
                "completed_at": "2026-12-03T00:02:50Z",
            },
        ],
    }


def test_three_complete_records_keep_every_part_and_group_wall_metrics() -> None:
    jobs = [job(0, 120), job(1, 180), job(2, 240)]
    report = summarize(jobs, dict.fromkeys(("0", "1", "2"), "Mutation stats cache: reused 0 test files; collect 3"))
    assert report["complete"] is True
    assert [row["job_id"] for row in report["jobs"]] == [0, 1, 2]
    assert report["groups"] == [
        {"run_id": 10, "attempt": 1, "route": "matrix", "parts": 3, "median_wall_seconds": 180, "max_wall_seconds": 240}
    ]
    assert report["jobs"][0]["queue_seconds"] == 60
    assert report["jobs"][0]["steps_seconds"] == {"install": 10, "collection": 100}
    assert report["jobs"][0]["residual_seconds"] == 10
    assert report["jobs"][0]["internal_collection_seconds"] is None
    assert report["jobs"][0]["selectors"] == {"reused": 0, "collected": 3}


def test_inline_and_attempts_never_mix_with_matrix_groups() -> None:
    jobs = [job(0), job(1, route="inline"), job(2, attempt=2)]
    report = summarize(jobs, dict.fromkeys(("0", "1", "2"), "Mutation stats cache: reused 2 test files; collect 1"))
    assert [(row["route"], row["attempt"]) for row in report["groups"]] == [
        ("matrix", 1),
        ("inline", 1),
        ("matrix", 2),
    ]


@pytest.mark.parametrize("conclusion", ["skipped", "cancelled", "failure"])
def test_non_success_jobs_are_explicit_exclusions(conclusion: str) -> None:
    row = job(0)
    row["conclusion"] = conclusion
    report = summarize([row], {"0": "Mutation stats cache: reused 0 test files; collect 1"})
    assert report["jobs"] == []
    assert report["excluded"] == [{"job_id": 0, "reason": conclusion}]


def test_empty_collection_is_excluded_and_missing_logs_are_incomplete() -> None:
    report = summarize([job(0), job(1)], {"0": "Mutation stats cache: reused 0 test files; collect 0"})
    assert report["complete"] is False
    assert report["excluded"] == [{"job_id": 0, "reason": "empty"}, {"job_id": 1, "reason": "missing logs"}]


@pytest.mark.parametrize("field", ["started_at", "completed_at"])
def test_missing_job_timestamps_cannot_produce_a_complete_report(field: str) -> None:
    row = job(0)
    row[field] = None
    report = summarize([row], {"0": "Mutation stats cache: reused 0 test files; collect 1"})
    assert report["complete"] is False
    assert report["excluded"] == [{"job_id": 0, "reason": "missing timestamps"}]


def test_skipped_inline_collection_never_becomes_a_measured_route() -> None:
    row = job(0, route="inline")
    row["steps"][1]["conclusion"] = "skipped"
    report = summarize([row], {"0": "Mutation stats cache: reused 0 test files; collect 1"})
    assert report["jobs"] == []
    assert report["excluded"] == [{"job_id": 0, "reason": "collection skipped"}]


def test_overlapping_steps_are_rejected_instead_of_hiding_negative_residual() -> None:
    row = job(0)
    row["steps"][1]["started_at"] = "2026-12-03T00:01:05Z"
    report = summarize([row], {"0": "Mutation stats cache: reused 0 test files; collect 1"})
    assert report["complete"] is False
    assert report["excluded"] == [{"job_id": 0, "reason": "overlapping steps"}]
