import json
import zipfile
from pathlib import Path
from typing import Any

import pytest

from scripts.ci_budget.mutation_stats import saved_report, summarize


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


@pytest.mark.feature("mutation-stats-timing-report")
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


@pytest.mark.feature("mutation-stats-timing-report")
def test_inline_and_attempts_never_mix_with_matrix_groups() -> None:
    jobs = [job(0), job(1, route="inline"), job(2, attempt=2)]
    report = summarize(jobs, dict.fromkeys(("0", "1", "2"), "Mutation stats cache: reused 2 test files; collect 1"))
    assert [(row["route"], row["attempt"]) for row in report["groups"]] == [
        ("matrix", 1),
        ("inline", 1),
        ("matrix", 2),
    ]


@pytest.mark.parametrize("conclusion", ["skipped", "cancelled", "failure"])
@pytest.mark.feature("mutation-stats-timing-report")
def test_non_success_jobs_are_explicit_exclusions(conclusion: str) -> None:
    row = job(0)
    row["conclusion"] = conclusion
    report = summarize([row], {"0": "Mutation stats cache: reused 0 test files; collect 1"})
    assert report["jobs"] == []
    assert report["excluded"] == [{"job_id": 0, "reason": conclusion}]


@pytest.mark.feature("mutation-stats-timing-report")
def test_empty_collection_is_excluded_and_missing_logs_are_incomplete() -> None:
    report = summarize([job(0), job(1)], {"0": "Mutation stats cache: reused 0 test files; collect 0"})
    assert report["complete"] is False
    assert report["excluded"] == [{"job_id": 0, "reason": "empty"}, {"job_id": 1, "reason": "missing logs"}]


@pytest.mark.parametrize("field", ["started_at", "completed_at"])
@pytest.mark.feature("mutation-stats-timing-report")
def test_missing_job_timestamps_cannot_produce_a_complete_report(field: str) -> None:
    row = job(0)
    row[field] = None
    report = summarize([row], {"0": "Mutation stats cache: reused 0 test files; collect 1"})
    assert report["complete"] is False
    assert report["excluded"] == [{"job_id": 0, "reason": "missing timestamps"}]


@pytest.mark.feature("mutation-stats-timing-report")
def test_skipped_inline_collection_never_becomes_a_measured_route() -> None:
    row = job(0, route="inline")
    row["steps"][1]["conclusion"] = "skipped"
    report = summarize([row], {"0": "Mutation stats cache: reused 0 test files; collect 1"})
    assert report["jobs"] == []
    assert report["excluded"] == [{"job_id": 0, "reason": "collection skipped"}]


@pytest.mark.feature("mutation-stats-timing-report")
def test_overlapping_steps_are_rejected_instead_of_hiding_negative_residual() -> None:
    row = job(0)
    row["steps"][1]["started_at"] = "2026-12-03T00:01:05Z"
    report = summarize([row], {"0": "Mutation stats cache: reused 0 test files; collect 1"})
    assert report["complete"] is False
    assert report["excluded"] == [{"job_id": 0, "reason": "overlapping steps"}]


@pytest.mark.parametrize(
    "timestamps",
    [
        (None, "2026-12-03T00:02:50Z"),
        ("2026-12-03T00:02:50Z", "2026-12-03T00:01:10Z"),
        ("2026-12-03T00:01:10Z", "2026-12-03T00:04:00Z"),
    ],
)
@pytest.mark.feature("mutation-stats-timing-report")
def test_incomplete_or_reversed_step_boundaries_are_incomplete(timestamps: tuple[str | None, str]) -> None:
    row = job(0)
    row["steps"][1]["started_at"], row["steps"][1]["completed_at"] = timestamps
    report = summarize([row], {"0": "Mutation stats cache: reused 0 test files; collect 1"})
    assert report["complete"] is False
    assert report["jobs"] == []


@pytest.mark.feature("mutation-stats-timing-report")
def test_a_log_without_selection_evidence_cannot_be_a_measured_run() -> None:
    report = summarize([job(0)], {"0": "job completed"})
    assert report["complete"] is False
    assert report["excluded"] == [{"job_id": 0, "reason": "missing selection counts"}]


@pytest.mark.feature("mutation-stats-timing-report")
def test_an_absent_queue_timestamp_stays_unknown() -> None:
    row = job(0)
    row.pop("created_at")
    report = summarize([row], {"0": "Mutation stats cache: reused 0 test files; collect 1"})
    assert report["jobs"][0]["queue_seconds"] is None


@pytest.mark.feature("mutation-stats-timing-report")
def test_saved_pages_and_archived_logs_reconcile_every_job(tmp_path: Path) -> None:
    metadata, archive = tmp_path / "jobs.json", tmp_path / "logs.zip"
    metadata.write_text(json.dumps([{"total_count": 2, "jobs": [job(0)]}, {"total_count": 2, "jobs": [job(1)]}]))
    with zipfile.ZipFile(archive, "w") as output:
        for index in (0, 1):
            output.writestr(
                f"{index}_mutation-stats ({index}).txt", "Mutation stats cache: reused 0 test files; collect 1"
            )
    report = saved_report(metadata, archive)
    assert report["complete"] is True
    assert len(report["jobs"]) == 2


@pytest.mark.feature("mutation-stats-timing-report")
def test_saved_nested_job_names_match_actions_archive_names(tmp_path: Path) -> None:
    metadata, archive = tmp_path / "jobs.json", tmp_path / "logs.zip"
    row = job(0)
    row["name"] = "mutation-stats / mutation-stats (after, 1)"
    metadata.write_text(json.dumps([{"total_count": 1, "jobs": [row]}]))
    with zipfile.ZipFile(archive, "w") as output:
        output.writestr(
            "0_mutation-stats _ mutation-stats (after, 1).txt",
            "Mutation stats cache: reused 0 test files; collect 1",
        )
    report = saved_report(metadata, archive)
    assert report["complete"] is True
    assert report["groups"][0]["variant"] == "after"


@pytest.mark.feature("mutation-stats-timing-report")
def test_saved_archive_cannot_attribute_logs_to_multiple_attempts(tmp_path: Path) -> None:
    metadata, archive = tmp_path / "jobs.json", tmp_path / "logs.zip"
    first, second = job(0), job(1, attempt=2)
    second["name"] = first["name"]
    metadata.write_text(json.dumps([{"total_count": 2, "jobs": [first, second]}]))
    with zipfile.ZipFile(archive, "w") as output:
        output.writestr("0_mutation-stats (0).txt", "Mutation stats cache: reused 0 test files; collect 1")
    with pytest.raises(ValueError, match="^An archive must contain one run attempt$"):
        saved_report(metadata, archive)


@pytest.mark.parametrize("rows", [[], [job(0), job(0)]])
@pytest.mark.feature("mutation-stats-timing-report")
def test_missing_or_duplicate_pages_cannot_grade_partial_metadata(tmp_path: Path, rows: list[dict[str, Any]]) -> None:
    metadata = tmp_path / "jobs.json"
    metadata.write_text(json.dumps([{"total_count": 2, "jobs": rows}]))
    with pytest.raises(ValueError, match="^Incomplete or duplicate job metadata$"):
        saved_report(metadata, tmp_path / "absent.zip")


@pytest.mark.feature("mutation-stats-timing-report")
def test_a_saved_archive_without_the_collection_log_is_incomplete(tmp_path: Path) -> None:
    metadata, archive = tmp_path / "jobs.json", tmp_path / "logs.zip"
    metadata.write_text(json.dumps([{"total_count": 1, "jobs": [job(0)]}]))
    with zipfile.ZipFile(archive, "w") as output:
        output.writestr("mutation-stats (0)/system.txt", "runner setup only")
    report = saved_report(metadata, archive)
    assert report["complete"] is False
    assert report["excluded"] == [{"job_id": 0, "reason": "missing logs"}]


@pytest.mark.feature("mutation-stats-timing-report")
def test_no_eligible_jobs_cannot_be_a_complete_measurement() -> None:
    report = summarize([job(0)], {"0": "Mutation stats cache: reused 0 test files; collect 0"})
    assert report["complete"] is False
    assert report["jobs"] == []


@pytest.mark.feature("mutation-stats-timing-report")
def test_nested_proof_job_names_keep_the_same_matrix_metric() -> None:
    row = job(0)
    row["name"] = "mutation-stats / mutation-stats (after, 1)"
    report = summarize([row], {"0": "Mutation stats cache: reused 0 test files; collect 1"})
    assert report["complete"] is True
    assert report["jobs"][0]["wall_seconds"] == 120


@pytest.mark.feature("mutation-stats-timing-report")
def test_before_and_after_proof_legs_have_separate_medians() -> None:
    before, after = job(0, 180), job(1)
    before["name"] = "mutation-stats / mutation-stats (before, 1)"
    after["name"] = "mutation-stats / mutation-stats (after, 1)"
    report = summarize(
        [before, after], dict.fromkeys(("0", "1"), "Mutation stats cache: reused 0 test files; collect 1")
    )
    assert [(group["variant"], group["median_wall_seconds"]) for group in report["groups"]] == [
        ("before", 180),
        ("after", 120),
    ]
    assert [row["repeat"] for row in report["jobs"]] == [1, 1]


@pytest.mark.feature("mutation-stats-timing-report")
@pytest.mark.parametrize("conclusion", ["failure", "cancelled", "skipped"])
def test_a_partial_matrix_never_reports_complete(conclusion: str) -> None:
    valid, invalid = job(0), job(1)
    invalid["conclusion"] = conclusion
    report = summarize(
        [valid, invalid], dict.fromkeys(("0", "1"), "Mutation stats cache: reused 0 test files; collect 1")
    )
    assert report["complete"] is False
    assert len(report["jobs"]) == 1


@pytest.mark.feature("mutation-stats-timing-report")
def test_post_setup_steps_remain_upload_cleanup_time() -> None:
    row = job(0)
    row["steps"].extend(
        [
            {
                "name": "Post Run actions/checkout@v4",
                "conclusion": "success",
                "started_at": "2026-12-03T00:02:50Z",
                "completed_at": "2026-12-03T00:02:55Z",
            },
            {
                "name": "Post Run actions/setup-python@v5",
                "conclusion": "success",
                "started_at": "2026-12-03T00:02:55Z",
                "completed_at": "2026-12-03T00:03:00Z",
            },
        ]
    )
    report = summarize([row], {"0": "Mutation stats cache: reused 0 test files; collect 1"})
    assert report["jobs"][0]["steps_seconds"] == {"install": 10, "collection": 100, "upload": 10}
    assert report["jobs"][0]["residual_seconds"] == 0


@pytest.mark.feature("mutation-stats-timing-report")
def test_complete_row_preserves_runner_labels_and_every_step_category() -> None:
    row = job(0)
    row["steps"] += [
        {"name": "Unused setup", "conclusion": "skipped"},
        {
            "name": "Unrecognized operation",
            "conclusion": "success",
            "started_at": "2026-12-03T00:02:50Z",
            "completed_at": "2026-12-03T00:02:55Z",
        },
        {
            "name": "Complete job",
            "conclusion": "success",
            "started_at": "2026-12-03T00:02:55Z",
            "completed_at": "2026-12-03T00:03:00Z",
        },
        {
            "name": "Post Run actions/setup-python@v5",
            "conclusion": "success",
            "started_at": "2026-12-03T00:03:00Z",
            "completed_at": "2026-12-03T00:03:00Z",
        },
    ]
    report = summarize([row], {"0": "Mutation stats cache: reused 2 test files; collect 2"})
    assert report["complete"] is True
    assert report["jobs"] == [
        {
            "job_id": 0,
            "run_id": 10,
            "attempt": 1,
            "route": "matrix",
            "labels": ["anton-oss-batch"],
            "wall_seconds": 120,
            "queue_seconds": 60,
            "steps_seconds": {"install": 10, "collection": 100, "other": 5, "upload": 5},
            "residual_seconds": 0,
            "internal_collection_seconds": None,
            "selectors": {"reused": 2, "collected": 2},
        }
    ]


@pytest.mark.feature("mutation-stats-timing-report")
def test_empty_and_skipped_routes_do_not_hide_later_complete_jobs() -> None:
    unrelated, empty, skipped = job(1), job(3), job(4, route="inline")
    unrelated["name"] = "unit"
    skipped["steps"][1]["conclusion"] = "skipped"
    report = summarize(
        [job(0), unrelated, empty, skipped, job(2)],
        {
            "0": "Mutation stats cache: reused 2 test files; collect 2",
            "2": "Mutation stats cache: reused 2 test files; collect 2",
            "3": "Mutation stats cache: reused 0 test files; collect 0",
        },
    )
    assert report["complete"] is True
    assert [row["job_id"] for row in report["jobs"]] == [0, 2]
    assert report["excluded"] == [
        {"job_id": 3, "reason": "empty"},
        {"job_id": 4, "reason": "collection skipped"},
    ]


@pytest.mark.feature("mutation-stats-timing-report")
@pytest.mark.parametrize(
    "timestamps, reason",
    [
        ({"started_at": None}, "missing step timestamps"),
        ({"completed_at": None}, "missing step timestamps"),
        ({"completed_at": "2026-12-03T00:01:09Z"}, "invalid step boundaries"),
        ({"completed_at": "2026-12-03T00:03:01Z"}, "invalid step boundaries"),
    ],
)
def test_rejected_step_boundaries_keep_the_exact_exclusion_reason(
    timestamps: dict[str, str | None], reason: str
) -> None:
    row = job(0)
    row["steps"][1].update(timestamps)
    report = summarize([row], {"0": "Mutation stats cache: reused 0 test files; collect 1"})
    assert report["complete"] is False
    assert report["excluded"] == [{"job_id": 0, "reason": reason}]


@pytest.mark.feature("mutation-stats-timing-report")
def test_an_unfinished_job_without_a_conclusion_is_explicitly_incomplete() -> None:
    row = job(0)
    row.update(status="in_progress", conclusion=None)
    report = summarize([row], {})
    assert report == {
        "complete": False,
        "jobs": [],
        "groups": [],
        "excluded": [{"job_id": 0, "reason": "incomplete"}],
    }


@pytest.mark.feature("mutation-stats-timing-report")
def test_archive_uses_only_the_matching_root_job_log(tmp_path: Path) -> None:
    metadata, archive = tmp_path / "jobs.json", tmp_path / "logs.zip"
    metadata.write_text(json.dumps([{"total_count": 1, "jobs": [job(0)]}]))
    with zipfile.ZipFile(archive, "w") as output:
        output.writestr("unrelated.txt", "Mutation stats cache: reused 0 test files; collect 0")
        output.writestr("nested/0_mutation-stats (0).txt", "Mutation stats cache: reused 0 test files; collect 999")
        output.writestr("0_mutation-stats (0).txt", "Mutation stats cache: reused 2 test files; collect 2")
    report = saved_report(metadata, archive)
    assert report["complete"] is True
    assert report["jobs"][0]["selectors"] == {"reused": 2, "collected": 2}


@pytest.mark.feature("mutation-stats-timing-report")
def test_a_single_part_inline_run_without_the_stats_cache_counts_as_collected() -> None:
    log = "\n".join(
        (
            "2026-12-03T16:32:10.3001852Z Mutation stats part: 1 of 1",
            "2026-12-03T16:32:10.3002218Z Mutation shard: 1 of 1",
            "2026-12-03T16:32:10.3002594Z Mutation stats phase: workspace preparation 0.42 s",
            "2026-12-03T16:32:10.3003029Z Mutation stats phase: mutant generation 1.61 s",
            "2026-12-03T16:32:10.3003416Z Mutation stats phase: test run 14.88 s",
        )
    )
    report = summarize([job(0, route="inline")], {"0": log})
    assert report["complete"] is True
    assert report["excluded"] == []
    assert [(row["route"], row["selectors"]) for row in report["jobs"]] == [("inline", None)]


@pytest.mark.feature("mutation-stats-timing-report")
def test_inline_phase_seconds_take_the_longest_part_within_the_collection_step() -> None:
    log = "\n".join(
        (
            "Mutation stats part: 1 of 2",
            "Mutation stats phase: workspace preparation 0.85 s",
            "Mutation stats phase: mutant generation 2.36 s",
            "Mutation stats cache: reused 0 test files; collect 487",
            'Mutation stats cache: misses {"no pointer": 487}; changed inputs []',
            "Mutation stats phase: cache graph 0.46 s",
            "Mutation stats phase: test run 80.22 s",
            "Mutation stats phase: cache save 18.49 s",
            "Mutation stats part: 2 of 2",
            "Mutation stats phase: workspace preparation 0.88 s",
            "Mutation stats phase: mutant generation 2.37 s",
            "Mutation stats cache: reused 0 test files; collect 487",
            'Mutation stats cache: misses {"no pointer": 487}; changed inputs []',
            "Mutation stats phase: cache graph 0.46 s",
            "Mutation stats phase: test run 75.92 s",
            "Mutation stats phase: cache save 18.44 s",
        )
    )
    row = summarize([job(0, route="inline")], {"0": log})["jobs"][0]
    assert row["internal_collection_seconds"] == {
        "workspace preparation": 0.88,
        "mutant generation": 2.37,
        "cache graph": 0.46,
        "test run": 80.22,
        "cache save": 18.49,
    }
    assert all(seconds <= row["steps_seconds"]["collection"] for seconds in row["internal_collection_seconds"].values())


@pytest.mark.feature("mutation-stats-timing-report")
def test_inline_phase_seconds_sum_within_a_part_before_the_longest_part() -> None:
    log = "\n".join(
        f"2026-12-04T01:35:41.9766869Z {line}"
        for line in (
            "Mutation stats part: 1 of 2",
            "Mutation stats cache: reused 0 test files; collect 2",
            "Mutation stats phase: test run 50.50 s",
            "Mutation stats phase: test run 30.25 s",
            "Mutation stats part: 2 of 2",
            "Mutation stats cache: reused 0 test files; collect 2",
            "Mutation stats phase: test run 60.50 s",
            "Mutation stats phase: cache save 5.00 s",
        )
    )
    report = summarize([job(0, route="inline")], {"0": log})
    assert report["jobs"][0]["internal_collection_seconds"] == {"test run": 80.75, "cache save": 5.0}


@pytest.mark.feature("mutation-stats-timing-report")
@pytest.mark.parametrize(
    ("route", "lines"),
    [
        (
            "matrix",
            (
                "Mutation stats part: 1 of 1",
                "Mutation stats phase: test run 40.50 s",
                "Mutation stats phase: test run 20.25 s",
            ),
        ),
        (
            "inline",
            (
                "Mutation stats part: 1 of 1",
                "Mutation stats phase: test run 40.50 s",
                "Mutation stats phase: test run 20.25 s",
            ),
        ),
        ("inline", ("Mutation stats phase: test run 40.50 s", "Mutation stats phase: test run 20.25 s")),
        (
            "inline",
            (
                "Mutation stats phase: test run 40.50 s",
                "Mutation stats part: 1 of 1",
                "Mutation stats phase: test run 20.25 s",
            ),
        ),
        (
            "matrix",
            (
                "Mutation stats part: 1 of 2",
                "Mutation stats phase: test run 40.50 s",
                "Mutation stats part: 2 of 2",
                "Mutation stats phase: test run 20.25 s",
            ),
        ),
    ],
)
def test_single_part_and_matrix_phase_seconds_keep_the_plain_sum(route: str, lines: tuple[str, ...]) -> None:
    log = "\n".join(("Mutation stats cache: reused 0 test files; collect 3", *lines))
    report = summarize([job(0, route=route)], {"0": log})
    assert report["jobs"][0]["internal_collection_seconds"] == {"test run": 60.75}


@pytest.mark.feature("mutation-stats-timing-report")
def test_phase_lines_without_a_test_run_are_not_collection_evidence() -> None:
    log = "Mutation stats part: 1 of 1\nMutation stats phase: workspace preparation 0.42 s\nMutation stats phase: mutant generation 1.61 s"
    report = summarize([job(0, route="inline")], {"0": log})
    assert report["complete"] is False
    assert report["excluded"] == [{"job_id": 0, "reason": "missing selection counts"}]


@pytest.mark.feature("mutation-stats-timing-report")
@pytest.mark.parametrize(
    ("route", "parts"),
    [("matrix", ["1 of 1"]), ("inline", ["1 of 2", "2 of 2"]), ("inline", []), ("inline", ["1 of 1", "1 of 1"])],
)
def test_phase_lines_count_only_for_a_single_part_inline_run(route: str, parts: list[str]) -> None:
    log = "".join(f"Mutation stats part: {part}\n" for part in parts) + "Mutation stats phase: test run 14.88 s"
    report = summarize([job(0, route=route)], {"0": log})
    assert report["complete"] is False
    assert report["excluded"] == [{"job_id": 0, "reason": "missing selection counts"}]


@pytest.mark.feature("mutation-stats-timing-report")
def test_cache_counts_win_over_phase_lines_in_a_cached_run() -> None:
    phase = "\nMutation stats phase: test run 3.50 s"
    report = summarize(
        [job(0), job(1)],
        {
            "0": "Mutation stats cache: reused 2 test files; collect 1" + phase,
            "1": "Mutation stats cache: reused 0 test files; collect 0" + phase,
        },
    )
    assert report["complete"] is True
    assert [row["selectors"] for row in report["jobs"]] == [{"reused": 2, "collected": 1}]
    assert report["excluded"] == [{"job_id": 1, "reason": "empty"}]
