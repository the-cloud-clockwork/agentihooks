from typing import Any

import pytest

from scripts.swarm import claim_hold, thin_task
from scripts.swarm.store import RedisStore, SwarmConfig
from tests.swarm.test_tick import FakeLedger

LAB_NOW = 1_800_000_000_000


def lab(wait_s: float | None, at: int, name: str = "pull_request") -> dict[str, Any]:
    """A stored lab block whose pull request class predicts ``wait_s`` seconds, read at ``at``."""
    entry = {"pending": 4, "running": 2, "predicted_wait_s": wait_s}
    capacity = {"classes": {name: entry}, "slots": {"total": 2, "busy": 2, "free": 0}}
    return {"url": "http://lab", "at": at, "capacity": capacity, "error": "", "error_at": 0}


@pytest.mark.feature("swarm-lab-behind-hold")
def test_a_stale_failed_missing_or_unpredicted_lab_reading_predicts_no_wait() -> None:
    from scripts.swarm import lab_capacity

    assert lab_capacity.behind(lab(35 * 60, LAB_NOW - 600_000), LAB_NOW) == 35
    assert lab_capacity.behind(lab(35 * 60, LAB_NOW - 600_001), LAB_NOW) == 0
    assert lab_capacity.behind(None, LAB_NOW) == 0
    assert lab_capacity.behind({"url": "http://lab", "error": "refused", "error_at": LAB_NOW}, LAB_NOW) == 0
    assert lab_capacity.behind(lab(35 * 60, LAB_NOW, "queue"), LAB_NOW) == 0
    unread = {"capacity": lab(35 * 60, LAB_NOW)["capacity"]}
    assert lab_capacity.behind(unread, lab_capacity.FRESH_MS + 1) == 0
    waits = [lab_capacity.behind(lab(wait, LAB_NOW), LAB_NOW) for wait in (None, -1.0, 0.0, 59.9, 1199.0)]
    assert waits == [0, 0, 0, 0, 19]


@pytest.mark.feature("swarm-lab-behind-hold")
def test_the_lab_threshold_reads_its_environment_variable():
    from scripts.swarm.health.findings import ENV, ci_behind_minutes

    assert ENV["ci_behind_minutes"] == "AGENTIHOOKS_HEALTH_CI_BEHIND_MINUTES"
    assert ci_behind_minutes({}) == 20
    assert ci_behind_minutes({"AGENTIHOOKS_HEALTH_CI_BEHIND_MINUTES": "45"}) == 45
    assert ci_behind_minutes({"AGENTIHOOKS_HEALTH_CI_BEHIND_MINUTES": "0"}) == 20
    assert ci_behind_minutes({"AGENTIHOOKS_HEALTH_CI_BEHIND_MINUTES": "1"}) == 1


@pytest.fixture
def running() -> RedisStore:
    import fakeredis

    store = RedisStore(fakeredis.FakeRedis(decode_responses=True))
    store.create(SwarmConfig("sw", "/repo", max_eng=2, max_ci=1))
    return store


@pytest.mark.feature("swarm-lab-behind-hold")
def test_a_full_lab_pool_the_swarm_reads_predicts_its_wait_and_keeps_no_task_from_a_claim(
    running: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading
    import time

    from scripts.ci_lab import metrics as lab_metrics
    from scripts.ci_lab.capacity import Load
    from scripts.swarm import lab_capacity
    from scripts.swarm import tick as tick_module
    from scripts.swarm.health.findings import ci_behind_minutes

    monkeypatch.delenv("AGENTIHOOKS_HEALTH_CI_BEHIND_MINUTES", raising=False)
    queued = {"pull_request": (900.0, 600.0)}
    full = Load(queued, {"pull_request": 2}, slots_total=2, slots_busy=2, frees_in=(900.0, 600.0))
    served: list[Load] = [full]
    server = lab_metrics.serve("127.0.0.1", 0, lambda: served[0], lab_metrics.Registry())
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}"
    rows = FakeLedger([{"id": "t1", "lane": "eng"}, {"id": "t2", "lane": "ci"}])

    def ready(lane: str) -> list[str]:
        return [task["id"] for task in tick_module.ready_in_order("sw", running, rows.rows, rows.state("sw"), lane)]

    try:
        now = int(time.time() * 1000)
        lab_capacity.capture(running, "sw", url, now)
        reading = lab_capacity.status(running, "sw")
        claimable = (ready("eng"), ready("ci"))
        served[0] = Load(queued, {}, slots_total=2, slots_busy=0)
        lab_capacity.capture(running, "sw", url, now)
        idle = lab_capacity.status(running, "sw")
    finally:
        server.shutdown()
        server.server_close()
    assert reading is not None
    assert reading["capacity"]["slots"] == {"total": 2, "busy": 2, "free": 0}
    assert reading["capacity"]["classes"]["pull_request"]["predicted_wait_s"] == 1500.0
    assert lab_capacity.behind(reading, now) == 25
    assert lab_capacity.behind(idle, now) <= ci_behind_minutes()
    assert claimable == (["t1"], ["t2"])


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
