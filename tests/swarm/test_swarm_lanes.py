from typing import Any

import pytest

from scripts.feature_checks import swarm_lane_shares, swarm_lane_walks
from scripts.swarm import fresh_proof, swarm_lanes
from scripts.swarm_ledger import ledger_swarm_lane

WEIGHTS = [60, 20, 20]

Task = dict[str, Any]


def ledger(*tasks: Task, phases: tuple[Task, ...] = ()) -> dict[str, Any]:
    return {"tasks": [{"state": "open", **task} for task in tasks], "phases": list(phases)}


def queue(**lanes: int) -> tuple[list[Task], dict[str, int]]:
    return [{"id": task} for task in lanes], lanes


def order(tasks: list[Task], lane_of: dict[str, int], live: dict[int, int], weights: list[int] = WEIGHTS) -> list[str]:
    return [task["id"] for task in swarm_lanes.interleave(tasks, lane_of, live, weights)]


@pytest.mark.feature("swarm-lane-shares")
def test_every_unfinished_task_works_in_its_own_lane() -> None:
    doc = ledger(
        {"id": "plain"},
        {"id": "second", "swarm_lane": 2, "state": "claimed"},
        {"id": "third", "phase": "p3"},
        {"id": "gone", "swarm_lane": 2, "state": "done"},
        phases=({"id": "p3", "swarm_lane": 3},),
    )
    assert swarm_lanes.work_lanes(doc) == {"plain": 1, "second": 2, "third": 3}


@pytest.mark.feature("swarm-lane-shares")
@pytest.mark.parametrize("field", ["depends_on", "parked_on"])
def test_a_lane_1_task_two_dependencies_below_a_lane_2_task_works_in_lane_2(field: str) -> None:
    doc = ledger(
        {"id": "deep"},
        {"id": "middle", field: ["deep"]},
        {"id": "waiting", "swarm_lane": 2, field: ["middle"]},
        {"id": "beside", field: ["deep"]},
    )
    assert swarm_lanes.work_lanes(doc) == {"deep": 2, "middle": 2, "waiting": 2, "beside": 1}


@pytest.mark.feature("swarm-lane-shares")
@pytest.mark.parametrize("lanes", [(2, 3), (3, 2)])
def test_a_task_both_lanes_wait_on_works_in_lane_2(lanes: tuple[int, int]) -> None:
    waiting = [{"id": f"w{lane}", "swarm_lane": lane, "depends_on": ["shared", f"only{lane}"]} for lane in lanes]
    found = swarm_lanes.work_lanes(ledger({"id": "shared"}, {"id": "only2"}, {"id": "only3"}, *waiting))
    assert found == {"shared": 2, "only2": 2, "only3": 3, "w2": 2, "w3": 3}


@pytest.mark.feature("swarm-lane-shares")
def test_a_lane_3_task_a_lane_2_task_waits_on_stays_in_lane_3() -> None:
    doc = ledger(
        {"id": "below"},
        {"id": "third", "swarm_lane": 3, "depends_on": ["below"]},
        {"id": "second", "swarm_lane": 2, "depends_on": ["third"]},
    )
    assert swarm_lanes.work_lanes(doc) == {"below": 2, "third": 3, "second": 2}


@pytest.mark.feature("swarm-lane-shares")
def test_a_finished_or_unknown_dependency_and_a_cycle_end_the_walk() -> None:
    doc = ledger(
        {"id": "under"},
        {"id": "gone", "state": "done", "depends_on": ["under"]},
        {"id": "a", "depends_on": ["b"]},
        {"id": "b", "depends_on": ["a"]},
        {"id": "waiting", "swarm_lane": 2, "depends_on": ["gone", "missing", "a"], "parked_on": None},
    )
    assert swarm_lanes.work_lanes(doc) == {"under": 1, "a": 2, "b": 2, "waiting": 2}


@pytest.mark.feature("swarm-lane-shares")
@pytest.mark.parametrize(
    ("weights", "seats", "wanting", "owed"),
    [
        (WEIGHTS, 10, {1, 2, 3}, {1: 6, 2: 2, 3: 2}),
        (WEIGHTS, 10, {1, 2}, {1: 8, 2: 2}),
        (WEIGHTS, 10, {2, 3}, {2: 5, 3: 5}),
        (WEIGHTS, 10, {3}, {3: 10}),
        (WEIGHTS, 2, {1, 2, 3}, {1: 1, 2: 1, 3: 0}),
        (WEIGHTS, 3, {1, 2, 3}, {1: 1, 2: 1, 3: 1}),
        (WEIGHTS, 0, {1, 2, 3}, {1: 0, 2: 0, 3: 0}),
        (WEIGHTS, 10, set(), {}),
        ([90, 5, 5], 4, {1, 2, 3}, {1: 2, 2: 1, 3: 1}),
        ([100, 0, 0], 10, {1, 3}, {1: 9, 3: 1}),
        ([100, 0, 0], 5, {2, 3}, {2: 3, 3: 2}),
    ],
)
def test_the_seats_each_wanting_lane_is_owed(
    weights: list[int], seats: int, wanting: set[int], owed: dict[int, int]
) -> None:
    assert swarm_lanes.targets(weights, seats, wanting) == owed


@pytest.mark.feature("swarm-lane-shares")
def test_lanes_without_claimable_room_leave_every_seat_free() -> None:
    asked: dict[int, int] = {}

    def room(lane: int, seats: int) -> int:
        asked[lane] = seats
        return 0

    assert swarm_lanes.shares(WEIGHTS, 10, {1, 2, 3}, room) == {1: 0, 2: 0, 3: 0}
    assert asked == {1: 6, 2: 2, 3: 2}


@pytest.mark.feature("swarm-lane-shares")
@pytest.mark.parametrize("lane", [1, 2])
def test_tasks_of_one_lane_come_back_unchanged(lane: int) -> None:
    tasks: list[Task] = [{"id": "focused", "rank": "high"}, {"id": "hot", "rank": "urgent"}, {"id": "last"}]
    lane_of = {task["id"]: lane for task in tasks}
    assert swarm_lanes.interleave(tasks, lane_of, {1: 4, 2: 1}, WEIGHTS) == tasks


@pytest.mark.feature("swarm-lane-shares")
def test_the_lane_furthest_under_its_share_comes_first() -> None:
    tasks, lane_of = queue(a1=1, a2=1, b1=2, b2=2, c1=3, c2=3)
    assert order(tasks, lane_of, {1: 6, 2: 0, 3: 0}) == ["b1", "b2", "c1", "c2", "a1", "a2"]


@pytest.mark.feature("swarm-lane-shares")
def test_ten_free_seats_go_out_by_the_weights_in_the_order_of_each_lane() -> None:
    lane_of = {f"{lane}-{at}": lane for lane in (3, 2, 1) for at in range(10)}
    placed = order([{"id": task} for task in lane_of], lane_of, {})
    head = [lane_of[task] for task in placed[:10]]
    assert [head.count(lane) for lane in (1, 2, 3)] == [6, 2, 2]
    for lane in (1, 2, 3):
        assert [task for task in placed if lane_of[task] == lane] == [f"{lane}-{at}" for at in range(10)]


@pytest.mark.feature("swarm-lane-shares")
def test_a_lane_with_nothing_ready_lends_its_share_by_the_weights() -> None:
    lane_of = {f"{lane}-{at}": lane for lane in (1, 2) for at in range(20)}
    head = [lane_of[task] for task in order([{"id": task} for task in lane_of], lane_of, {3: 2})[:20]]
    assert [head.count(lane) for lane in (1, 2)] == [15, 5]


@pytest.mark.feature("swarm-lane-shares")
def test_urgent_tasks_come_first_and_count_for_their_lane() -> None:
    tasks, lane_of = queue(a1=1, b1=2, hot1=1, c1=3, hot2=2)
    for task in tasks:
        task["rank"] = "urgent" if task["id"].startswith("hot") else "normal"
    assert order(tasks, lane_of, {1: 6}) == ["hot1", "hot2", "c1", "b1", "a1"]


@pytest.mark.feature("swarm-lane-shares")
@pytest.mark.parametrize(
    ("broken", "stand_in"),
    [
        ("", None),
        ("work_lanes", lambda doc: {task["id"]: task.get("swarm_lane", 1) for task in doc["tasks"]}),
        ("targets", lambda _, seats, wanting: dict.fromkeys(wanting, seats // len(wanting))),
        ("interleave", lambda tasks, *_: list(tasks)),
        ("URGENT", "no rank"),
    ],
)
def test_the_registered_check_passes_and_fails_once_an_answer_breaks(
    monkeypatch: pytest.MonkeyPatch, broken: str, stand_in: Any
) -> None:
    assert fresh_proof.CHECKS["swarm-lane-shares"] is swarm_lane_shares.answers
    if broken:
        monkeypatch.setattr(swarm_lanes, broken, stand_in)
    assert swarm_lane_shares.answers() is (broken == "")


@pytest.mark.feature("swarm-lane-shares")
def test_the_work_lanes_are_the_lanes_each_task_reads_alone() -> None:
    doc = ledger(
        {"id": "own", "swarm_lane": 3, "phase": "second"},
        {"id": "plain", "phase": "second"},
        {"id": "gone", "swarm_lane": 2, "state": "done"},
        {"id": "gone", "swarm_lane": 3, "state": "done"},
        {"id": "review", "kind": "review", "description": "Review the change. Author task plain."},
        {"id": "review-gone", "kind": "review", "description": "Review the change. Author task gone."},
        {"id": "review-own", "kind": "review", "swarm_lane": 3, "description": "Review it. Author task plain."},
        {"id": "review-unknown", "kind": "review", "description": "Review it. Author task nobody.", "phase": "second"},
        {"id": "same", "phase": "same"},
        {"id": "unlaned", "phase": "first"},
        {"id": "unknown", "phase": "missing"},
        {"id": "no-phase", "phase": None},
        phases=(
            {"id": "first"},
            {"id": "second", "swarm_lane": 2},
            {"id": "same", "swarm_lane": 3},
            {"id": "same", "swarm_lane": 2},
        ),
    )
    found = swarm_lanes.work_lanes(doc)
    assert found == {
        "own": 3,
        "plain": 2,
        "review": 2,
        "review-gone": 2,
        "review-own": 3,
        "review-unknown": 2,
        "same": 3,
        "unlaned": 1,
        "unknown": 1,
        "no-phase": 1,
    }
    assert found == {task["id"]: ledger_swarm_lane.effective(task, doc) for task in doc["tasks"] if task["id"] in found}
    assert swarm_lanes.work_lanes({"tasks": [{"id": "bare", "phase": "p1"}]}) == {"bare": 1}


@pytest.mark.feature("swarm-lane-shares")
@pytest.mark.parametrize("broken", [False, True])
def test_a_ledger_of_live_size_is_walked_a_few_times_and_the_check_fails_on_a_walk_per_task(
    monkeypatch: pytest.MonkeyPatch, broken: bool
) -> None:
    def one_by_one(doc: dict[str, Any]) -> dict[str, int]:
        return {task["id"]: ledger_swarm_lane.effective(task, doc) for task in doc["tasks"] if task["state"] != "done"}

    assert fresh_proof.CHECKS["swarm-lane-walks"] is swarm_lane_walks.few
    if broken:
        monkeypatch.setattr(swarm_lanes, "work_lanes", one_by_one)
    assert swarm_lane_walks.few() is not broken
