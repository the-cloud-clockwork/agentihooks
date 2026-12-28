"""The swarm lane arithmetic: the lane each task works in, the seats each lane is owed, the order that serves them."""

from collections import Counter, deque
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from typing import TYPE_CHECKING, Any, NamedTuple

from scripts.swarm_ledger import ledger_swarm_lane

if TYPE_CHECKING:
    from scripts.swarm.store import AgentRecord

__all__ = ["Split", "held_tasks", "interleave", "shares", "split", "targets", "work_lanes"]

URGENT = "urgent"


def work_lanes(doc: dict[str, Any]) -> dict[str, int]:
    """The lane of every unfinished task, a lane 1 task taking the lane of the task that waits on it, 2 before 3."""
    rows = {task["id"]: task for task in doc.get("tasks", []) if task.get("state") != "done"}
    own = ledger_swarm_lane.effective_all(rows.values(), doc)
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


def shares(
    weights: Sequence[int], seats: int, wanting: Collection[int], room: Callable[[int, int], int]
) -> dict[int, int]:
    """The seats of ``targets``, none above what its lane can fill, the rest going to the others by their weights;
    ``room`` answers the seats a lane fills, counted as far as the given number."""
    owed: dict[int, int] = {}
    rest = set(wanting)
    while rest:
        share = targets(weights, seats - sum(owed.values()), rest)
        full = {lane: held for lane, asked in share.items() if (held := room(lane, asked)) < asked}
        if not full:
            return owed | share
        owed |= full
        rest -= full.keys()
    return owed


def interleave(
    tasks: Iterable[dict[str, Any]],
    lane_of: Mapping[str, int],
    live: Mapping[int, int],
    weights: Sequence[int],
    back: Collection[str] = (),
) -> list[dict[str, Any]]:
    """The tasks with urgent ones first, then each next one from the lane furthest under its share of the seats.

    The seats are the live agents of the lanes with a task left and the tasks already placed in them, so a lane
    with none left lends its share to the others by their weights. Tasks of one single lane keep the order they
    came in, and so does a follow up in ``back`` inside its lane, whatever its rank.
    """
    given = list(tasks)
    if len({lane_of[task["id"]] for task in given}) < 2:
        return given
    placed = [task for task in given if task.get("rank") == URGENT and task["id"] not in back]
    first = {task["id"] for task in placed}
    lanes: dict[int, deque[dict[str, Any]]] = {}
    for task in given:
        if task["id"] not in first:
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


class Split(NamedTuple):
    """The lane each task works in, the live worker agents of each lane, the lane weights, the Doctor's fix phase and
    the follow ups no operator order, rank pin or backed focus lifts."""

    lanes: dict[str, int]
    live: Counter[int]
    weights: Sequence[int]
    fix: str
    back: Collection[str]

    def deal(self, tasks: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
        """The tasks interleaved by the lane shares, a task of the fix phase kept at its place."""
        given = list(tasks)
        free = [task for task in given if not self._fixed(task)]
        moved = iter(interleave(free, self.lanes, self.live, self.weights, self.back))
        return [task if self._fixed(task) else next(moved) for task in given]

    def several(self, task_ids: Iterable[str]) -> bool:
        """Whether the tasks work in more than one lane."""
        return len({self.lanes[task_id] for task_id in task_ids}) > 1

    def _fixed(self, task: dict[str, Any]) -> bool:
        return bool(self.fix) and task.get("phase") == self.fix


def split(doc: dict[str, Any], held: Iterable[str], weights: Sequence[int], fix: str, back: Collection[str]) -> Split:
    """The split of the ledger ``doc`` while live worker agents hold the tasks ``held``, one entry an agent."""
    lanes = work_lanes(doc)
    return Split(lanes, Counter(lanes[task_id] for task_id in held if task_id in lanes), weights, fix, back)


def held_tasks(agents: Iterable["AgentRecord"]) -> tuple[str, ...]:
    """The task of each live worker agent."""
    from scripts.events.scope import LANES
    from scripts.swarm.execution import TERMINAL_STATES

    return tuple(agent.task for agent in agents if agent.lane in LANES and agent.state not in TERMINAL_STATES)
