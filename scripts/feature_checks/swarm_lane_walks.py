"""Live check that the installed swarm lane module reads the lanes of a ledger of live size in a few walks over its phases
and tasks, asked over one ledger held in memory. It counts walks, so the speed of the machine does not matter."""

from collections.abc import Iterator
from typing import Any

from scripts.swarm import swarm_lanes

PHASES, TASKS, OPEN, REVIEW_EVERY = 1400, 15000, 5800, 10


class Walked(list[dict[str, Any]]):
    """Rows that count how often they are walked from the start."""

    walks = 0

    def __iter__(self) -> Iterator[dict[str, Any]]:
        self.walks += 1
        return super().__iter__()


def _task(at: int) -> dict[str, Any]:
    row = {"id": f"t{at}", "state": "open" if at < OPEN else "done"}
    if at % REVIEW_EVERY:
        return {**row, "phase": f"p{at % PHASES}"}
    return {**row, "kind": "review", "description": f"Review the change. Author task t{at + 1}."}


def _lane(at: int) -> int:
    return (at if at % REVIEW_EVERY else at + 1) % PHASES % 3 + 1


def few() -> bool:
    """Whether every open task reads its phase's lane, a review that of the task it reviews, and the phases are walked
    once and the tasks at most twice for all of them together."""
    phases = Walked({"id": f"p{at}", "swarm_lane": at % 3 + 1} for at in range(PHASES))
    tasks = Walked(_task(at) for at in range(TASKS))
    lanes = swarm_lanes.work_lanes({"tasks": tasks, "phases": phases})
    return lanes == {f"t{at}": _lane(at) for at in range(OPEN)} and phases.walks == 1 and tasks.walks <= 2
