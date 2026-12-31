import json
from pathlib import Path

import pytest

from scripts.drills import work_ledger
from scripts.drills.work_compare import summary
from tests.drills.test_work_compare_contract import saved, work_row

BETWEEN = "last change is between source readings"
UNTIMED = "source keeps no valid last change time"


@pytest.mark.feature("drill-compare-summary-names-rows")
def test_summary_keeps_the_counts_names_lost_rows_and_counts_unproven_by_kind_and_reason() -> None:
    lost = work_row({"id": "gone", "input_prompt": "private words", "changed_ms": 7})
    result = {
        "present": [work_row(), work_row({"id": "two"})],
        "settled": [],
        "reclaimed": [],
        "lost": [lost],
        "duplicates": [],
        "dead_grew": [],
        "unproven": [
            {**work_row({"id": "three"}), "reason": BETWEEN},
            {**work_row({"id": "four"}), "reason": BETWEEN},
            {**work_row({"id": "five", "kind": "inbox"}), "reason": UNTIMED},
            {"swarm": "drill", "name": "engineer-one", "generation": 2, "kind": "duplicate", "reason": UNTIMED},
        ],
    }

    assert summary(result) == {
        "present": 2,
        "settled": 0,
        "reclaimed": 0,
        "lost": 1,
        "duplicates": 0,
        "dead_grew": 0,
        "unproven": 4,
        "unproven_reasons": {
            f"duplicate: {UNTIMED}": 1,
            f"inbox: {UNTIMED}": 1,
            f"spoke-work: {BETWEEN}": 2,
        },
        "lost_rows": [
            {
                "id": "gone",
                "kind": "spoke-work",
                "swarm": "drill",
                "key": "work-one",
                "state": "working",
                "name": "engineer-one",
                "owner": "engineer-one",
                "task": "task-one",
                "task_generation": 4,
                "execution": "execution-one",
                "generation": 2,
                "event": "offer-one",
                "source": "redis",
                "revision": 10,
                "changed_ms": 7,
            }
        ],
        "untimed_rows": [
            {
                "id": "five",
                "kind": "inbox",
                "swarm": "drill",
                "key": "work-one",
                "state": "working",
                "name": "engineer-one",
                "owner": "engineer-one",
                "task": "task-one",
                "task_generation": 4,
                "execution": "execution-one",
                "generation": 2,
                "event": "offer-one",
                "source": "redis",
                "revision": 10,
            },
            {"swarm": "drill", "name": "engineer-one", "generation": 2, "kind": "duplicate"},
        ],
    }


@pytest.mark.feature("drill-compare-summary-names-rows")
def test_summary_of_a_compare_without_observation_times_has_no_unproven_part() -> None:
    result = {name: [] for name in ("present", "settled", "reclaimed", "lost", "duplicates", "dead_grew")}

    assert summary(result) == {**dict.fromkeys(result, 0), "unproven_reasons": {}, "lost_rows": [], "untimed_rows": []}


@pytest.mark.feature("drill-compare-summary-names-rows")
def test_the_compare_command_prints_that_summary_and_keeps_its_exit(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    before, after = saved(), saved()
    before["work"] = [work_row()]
    for name, copy in (("before.json", before), ("after.json", after)):
        (tmp_path / name).write_text(json.dumps(copy))

    assert work_ledger.main(["compare", str(tmp_path / "before.json"), str(tmp_path / "after.json"), "--summary"]) == 1

    printed = json.loads(capsys.readouterr().out)
    assert printed["lost"] == 1
    assert [row["id"] for row in printed["lost_rows"]] == ["work-one"]
    assert printed["unproven_reasons"] == {}
