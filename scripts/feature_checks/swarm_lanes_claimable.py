"""Live check that the installed package gives a swarm lane seats only for work an agent may claim, answers the lane a
task takes from its phase, and lets a master and the slave of the front door alike set lanes, over data held in memory."""

from types import SimpleNamespace
from typing import Any

WAITING: dict[str, Any] = {"id": "waiting", "state": "open", "lane": "eng", "swarm_lane": 2, "awaiting": "fresh"}
READY: dict[str, Any] = {"id": "ready", "state": "open", "lane": "eng", "swarm_lane": 3}
LATE: dict[str, Any] = {"id": "late", "state": "open", "lane": "eng", "phase": "p1"}
SETTERS = {
    "master@a1b2c3-0001": ("master-2@probe", True),
    "slave@a1b2c3-0002": ("slave@probe", True),
    "slave@a1b2c3-0003": ("slave-2@probe", False),
    "engineer@a1b2c3-0004": ("eng-1@probe", False),
}


def shares() -> list[int]:
    """The share of each lane while ten agents work in lane 1, lane 2 holds a fix that waits for its release and lane 3
    an open task."""
    from scripts.swarm import status
    from scripts.swarm.store import AgentRecord, SwarmConfig

    held = [{"id": f"held{at}", "state": "claimed", "lane": "eng"} for at in range(10)]
    agents = [AgentRecord(f"agent {at}", "eng", f"held{at}") for at in range(10)]
    found = status.lane_rows({"tasks": [*held, WAITING, READY]}, SwarmConfig("probe", "/repo", 1, 1), agents)
    return [row["share"] for row in found.values()]


def sets(name: str, seat: str) -> bool:
    """Whether the agent on the seat sets lanes."""
    from scripts.swarm_v2 import slave_seats

    def seat_of(_: str) -> str:
        return seat

    return slave_seats.sets_lanes(name, lambda: SimpleNamespace(get=seat_of))


def answers() -> bool:
    from scripts.swarm_ledger.api import routes

    lanes = routes.row_lanes([(0, LATE)], [LATE], [{"id": "p1", "swarm_lane": 2}])
    allowed = {name: sets(name, seat) for name, (seat, _) in SETTERS.items()}
    return (
        shares() == [9, 0, 1] and lanes == {"late": 2} and allowed == {name: may for name, (_, may) in SETTERS.items()}
    )
