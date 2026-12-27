"""Live check that the installed swarm hands the next free seats to the swarm lane furthest under its share, asked over
one ledger held in memory."""

from typing import Any

SLUG = "probe"
WEIGHTS = [60, 20, 20]
READY: list[dict[str, Any]] = [
    {"id": "plain"},
    {"id": "hot", "rank": "urgent"},
    {"id": "deep"},
    {"id": "page", "swarm_lane": 2},
]
LINE = ["hot", "deep", "page", "plain"]


def _admits(task: dict[str, Any]) -> bool:
    return True


def _ledger() -> dict[str, Any]:
    busy = [{"id": f"busy{at}", "state": "claimed"} for at in range(6)]
    waiting = {"id": "waiting", "swarm_lane": 2, "depends_on": ["deep"]}
    rows: list[dict[str, Any]] = [*READY, waiting, *busy]
    tasks = [{"state": "open", "lane": "eng", "phase": "p1", **row} for row in rows]
    return {"plans": [], "phases": [{"id": "p1", "depends_on": []}], "slices": [], "tasks": tasks, "freezes": []}


def dealt() -> bool:
    """Whether six busy lane 1 agents leave an urgent task first, then the two lane 2 tasks, one of them a lane 1 task
    that lane 2 work waits on, then the lane 1 task, alike in the hub's offers and the dispatcher's claim order."""
    from scripts.swarm import dispatcher, readiness, swarm_lanes
    from scripts.swarm.store import AgentRecord, SwarmConfig
    from scripts.swarm_ledger.repository import hierarchy

    doc = _ledger()
    rows: dict[str, dict[str, Any]] = {task["id"]: task for task in doc["tasks"]}
    held = swarm_lanes.held_tasks(AgentRecord(f"agent {at}", "eng", f"busy{at}") for at in range(6))
    graph: dict[str, Any] = hierarchy.project(doc)[0]  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    view = readiness.Snapshot(SLUG, rows, doc, graph, "", lambda _: False, _admits, WEIGHTS, held)
    key = dispatcher.claim_key(SwarmConfig(SLUG, "/repo", 1, 1, lane_weights=WEIGHTS), doc, held)
    claims = sorted((rows[task["id"]] for task in READY), key=key) if key else []
    return [event.key for event in readiness.offers(view, 0)] == LINE == [task["id"] for task in claims]
