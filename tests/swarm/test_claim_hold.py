"""What the hold module still answers beside the holds: whether a plan task's target is settled and which open work the
thin check grades, and the lab reading the Doctor reports."""

import time
from typing import Any

import pytest

from scripts.swarm import claim_hold, lab_capacity, thin_task
from scripts.swarm.health.findings import ENV, ci_behind_minutes

LAB_NOW = 1_800_000_000_000


def lab(wait_s: float | None, at: int | None = None, name: str = "pull_request") -> dict[str, Any]:
    """A stored lab block whose pull request class predicts ``wait_s`` seconds, read at ``at`` or now."""
    entry = {"pending": 4, "running": 2, "predicted_wait_s": wait_s}
    read = int(time.time() * 1000) if at is None else at
    capacity = {"classes": {name: entry}, "slots": {"total": 2, "busy": 2, "free": 0}}
    return {"url": "http://lab", "at": read, "capacity": capacity, "error": "", "error_at": 0}


@pytest.mark.feature("swarm-lab-behind-reading")
def test_a_fresh_lab_reading_gives_its_whole_minutes_and_a_stale_failed_missing_or_unpredicted_one_gives_none() -> None:
    assert lab_capacity.behind(lab(35 * 60, LAB_NOW - 600_000), LAB_NOW) == 35
    assert lab_capacity.behind(lab(35 * 60, LAB_NOW - 600_001), LAB_NOW) == 0
    assert lab_capacity.behind(None, LAB_NOW) == 0
    assert lab_capacity.behind({"url": "http://lab", "error": "refused", "error_at": LAB_NOW}, LAB_NOW) == 0
    assert lab_capacity.behind(lab(35 * 60, LAB_NOW, "queue"), LAB_NOW) == 0
    unread = {"capacity": lab(35 * 60)["capacity"]}
    assert lab_capacity.behind(unread, lab_capacity.FRESH_MS + 1) == 0
    waits = (None, -1.0, 0.0, 59.9, 1199.0)
    assert [lab_capacity.behind(lab(wait, LAB_NOW), LAB_NOW) for wait in waits] == [0, 0, 0, 0, 19]


@pytest.mark.feature("swarm-lab-behind-reading")
def test_the_lab_threshold_reads_its_environment_variable() -> None:
    assert ENV["ci_behind_minutes"] == "AGENTIHOOKS_HEALTH_CI_BEHIND_MINUTES"
    assert ci_behind_minutes({}) == 20
    assert ci_behind_minutes({"AGENTIHOOKS_HEALTH_CI_BEHIND_MINUTES": "45"}) == 45
    assert ci_behind_minutes({"AGENTIHOOKS_HEALTH_CI_BEHIND_MINUTES": "0"}) == 20
    assert ci_behind_minutes({"AGENTIHOOKS_HEALTH_CI_BEHIND_MINUTES": "1"}) == 1


@pytest.mark.feature("swarm-unfrozen-task-grading")
@pytest.mark.parametrize(
    "plan,target",
    [
        ({"out_of_scope": True}, {}),
        ({}, {"out_of_scope": True}),
        ({}, {"done": True}),
        ({}, {"state": "done"}),
        ({}, {"enhancement": "planned"}),
        ({}, {"enhancement": "skipped"}),
    ],
)
def test_a_planner_whose_target_needs_no_more_planning_is_settled(plan: dict[str, Any], target: dict[str, Any]) -> None:
    rows = {"t1": {"id": "t1", **target}, "t2": {"id": "t2"}}
    assert claim_hold.settled({"id": "enhance-t1", "enhances": "t1", **plan}, rows) == claim_hold.SETTLED.format("t1")


@pytest.mark.feature("swarm-unfrozen-task-grading")
@pytest.mark.parametrize(
    "plan,target",
    [
        ({"enhances": ""}, {"done": True}),
        ({"enhances": "t9"}, {}),
        ({"enhances": "t1"}, {}),
        ({"enhances": "t1"}, {"state": "claimed", "enhancement": "needed"}),
        ({"enhances": "t1"}, {"state": "open", "enhancement": ""}),
        ({"enhances": "t1", "out_of_scope": False}, {"out_of_scope": False, "done": False}),
    ],
)
def test_a_planner_whose_target_still_needs_planning_is_not_settled(
    plan: dict[str, Any], target: dict[str, Any]
) -> None:
    rows = {"t1": {"id": "t1", **target}, "t2": {"id": "t2", "done": True}}
    assert claim_hold.settled({"id": "enhance-t1", **plan}, rows) == ""


@pytest.mark.feature("swarm-unfrozen-task-grading")
@pytest.mark.parametrize(
    "task",
    [
        {"id": "t1", "description": "Thin."},
        {"id": "t1", "lane": "eng", "state": "open", "description": "Thin."},
        {"id": "t1", "lane": "ci", "description": "Thin."},
        {"id": "t1", "lane": "eng"},
    ],
)
def test_open_unstarted_lab_work_is_graded_by_the_thin_check(task: dict[str, Any]) -> None:
    problems = claim_hold.grading(task)
    assert problems
    assert problems == thin_task.thin({"description": "", **task})


@pytest.mark.feature("swarm-unfrozen-task-grading")
@pytest.mark.parametrize(
    "change",
    [
        {"lane": "plan"},
        {"lane": "ops"},
        {"out_of_scope": True},
        {"done": True},
        {"state": "claimed"},
        {"state": "parked"},
        {"branch": "engineer-1"},
        {"pr_url": "https://github.com/acme/app/pull/1"},
    ],
)
def test_other_work_is_not_graded_by_the_thin_check(change: dict[str, Any]) -> None:
    assert claim_hold.grading({"id": "t1", "lane": "eng", "state": "open", "description": "Thin.", **change}) == []
