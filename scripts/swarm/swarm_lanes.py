"""The swarm lane arithmetic: the lane each task works in, the seats each lane is owed, the order that serves them."""

from collections import deque
from collections.abc import Collection, Iterable, Mapping, Sequence
from typing import Any

from scripts.swarm_ledger import ledger_swarm_lane

__all__ = ["interleave", "targets", "work_lanes"]

URGENT = "urgent"


def work_lanes(doc: dict[str, Any]) -> dict[str, int]:
    """The lane of every unfinished task, a lane 1 task taking the lane of the task that waits on it, 2 before 3."""
    rows = {task["id"]: task for task in doc.get("tasks", []) if task.get("state") != "done"}
    own = {task_id: ledger_swarm_lane.effective(task, doc) for task_id, task in rows.items()}
    waiting: dict[str, int] = {}
    for lane in (3, 2):
        seeds = [task_id for task_id, found in own.items() if found == lane]
        waiting |= dict.fromkeys(_waited_on(seeds, rows), lane)
    return {task_id: waiting.get(task_id, lane) if lane == 1 else lane for task_id, lane in own.items()}


def _waited_on(seeds: list[str], rows: dict[str, dict[str, Any]]) -> set[str]:
    met, ahead = set(seeds), [*seeds]
    while ahead:
        row = rows[ahead.pop()]
        named: list[str] = [*(row.get("depends_on") or []), *(row.get("parked_on") or [])]
        fresh = (rows.keys() & named) - met
        met |= fresh
        ahead += fresh
    return met


def targets(weights: Sequence[int], seats: int, wanting: Collection[int]) -> dict[int, int]:
    """The seats each wanting lane is owed by its weight, one at least while the seats cover the wanting lanes."""
    share = {lane: weights[lane - 1] for lane in sorted(wanting)}
    if not any(share.values()):
        share = dict.fromkeys(share, 1)
    total = sum(share.values())
    owed = {lane: seats * weight // total for lane, weight in share.items()}
    by_rest = sorted(share, key=lambda lane: -(seats * share[lane] % total))
    for lane in by_rest[: seats - sum(owed.values())]:
        owed[lane] += 1
    for lane in [lane for lane in owed if not owed[lane] and seats >= len(owed)]:
        owed[max(owed, key=lambda other: (owed[other], other))] -= 1
        owed[lane] = 1
    return owed


def interleave(
    tasks: Iterable[dict[str, Any]], lane_of: Mapping[str, int], live: Mapping[int, int], weights: Sequence[int]
) -> list[dict[str, Any]]:
    """The tasks with urgent ones first, then each next one from the lane furthest under its share of the seats.

    The seats are the live agents of the lanes with a task left and the tasks already placed in them, so a lane
    with none left lends its share to the others by their weights. Tasks of one single lane keep the order they
    came in.
    """
    given = list(tasks)
    if len({lane_of[task["id"]] for task in given}) < 2:
        return given
    placed = [task for task in given if task.get("rank") == URGENT]
    lanes: dict[int, deque[dict[str, Any]]] = {}
    for task in given:
        if task.get("rank") != URGENT:
            lanes.setdefault(lane_of[task["id"]], deque()).append(task)
    held = {lane: live.get(lane, 0) + sum(lane_of[task["id"]] == lane for task in placed) for lane in lanes}
    while lanes:
        owed = targets(weights, sum(held[lane] for lane in lanes) + 1, lanes)
        lane = min(lanes, key=lambda lane: (held[lane] - owed[lane], lane))
        placed.append(lanes[lane].popleft())
        held[lane] += 1
        if not lanes[lane]:
            del lanes[lane]
    return placed
