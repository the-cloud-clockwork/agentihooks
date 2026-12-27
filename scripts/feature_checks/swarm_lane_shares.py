"""Live check that the installed swarm lane module answers the work lane, the seats owed and the task order, asked over
one ledger held in memory."""

from typing import Any

from scripts.swarm import swarm_lanes

WEIGHTS = (60, 20, 20)


def answers() -> bool:
    """Whether a lane 1 task two dependencies below a lane 2 task works in lane 2, ten seats split 6, 2, 2 and 8, 2
    without lane 3, and an urgent task comes first, then the lane furthest under its share."""
    ready: list[dict[str, Any]] = [{"id": "plain"}, {"id": "hot", "rank": "urgent"}, {"id": "deep"}]
    held: list[dict[str, Any]] = [
        {"id": "middle", "depends_on": ["deep"]},
        {"id": "waiting", "swarm_lane": 2, "depends_on": ["middle"]},
    ]
    lanes = swarm_lanes.work_lanes({"tasks": [*ready, *held], "phases": []})
    owed = [swarm_lanes.targets(WEIGHTS, 10, wanting) for wanting in ((1, 2, 3), (1, 2))]
    order = [task["id"] for task in swarm_lanes.interleave(ready, lanes, {1: 6}, WEIGHTS)]
    return (
        lanes == {"plain": 1, "hot": 1, "deep": 2, "middle": 2, "waiting": 2}
        and owed == [{1: 6, 2: 2, 3: 2}, {1: 8, 2: 2}]
        and order == ["hot", "deep", "plain"]
    )
