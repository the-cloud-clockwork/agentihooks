"""Live check that the installed swarm status counts the tasks and agents of each swarm lane, and that the installed
ledger page shows them in its metrics column, over a ledger held in memory."""

import json
from typing import Any

from scripts.feature_checks import swarm_lane_row_pick as page

INTENT = "probe line"
LEDGER: dict[str, Any] = {
    "phases": [{"id": "p3", "swarm_lane": 3}],
    "tasks": [
        {"id": "plain", "state": "claimed"},
        {"id": "needed", "state": "claimed"},
        {"id": "waiting", "state": "open", "swarm_lane": 2, "depends_on": ["needed"]},
        {"id": "third", "state": "open", "phase": "p3"},
        {"id": "gone", "state": "done"},
        {"id": "outside", "state": "open", "out_of_scope": True},
    ],
}
COUNTED: dict[str, Any] = {
    "1": {"tasks": 1, "agents": 1, "share": 1, "intent": ""},
    "2": {"tasks": 2, "agents": 1, "share": 1, "intent": INTENT},
    "3": {"tasks": 1, "agents": 0, "share": 0, "intent": ""},
}
PLACED = 'row("In PR", figure(counts.pr)),\n    ...laneRows(row, tasks),'
STANDINS = """const row = (label, value, extra, title = null) => [label, value, title];
const doc = { phases: [{ id: "p3", swarm_lane: 3 }] };
const tasks = [{ id: "own", swarm_lane: 2 }, { id: "third", phase: "p3" }, { id: "gone", state: "done" }];
"""
PLAY = """
const bound = laneRows(row, tasks);
swarm = null;
console.log(JSON.stringify({ bound, alone: laneRows(row, tasks) }));
"""
SHOWN: dict[str, Any] = {
    "bound": [
        ["Lane 1", "1 task · 1 of 1 agents", None],
        ["Lane 2", "2 tasks · 1 of 1 agents", INTENT],
        ["Lane 3", "1 task · 0 of 0 agents", None],
    ],
    "alone": [["Lane 1", "0 tasks", None], ["Lane 2", "1 task", None], ["Lane 3", "1 task", None]],
}


def counts() -> dict[str, Any]:
    """The lane figures the installed status answers for the ledger of this check."""
    from scripts.swarm import status
    from scripts.swarm.store import AgentRecord, SwarmConfig

    config = SwarmConfig("probe", "/repo", 1, 1, lane_intents={2: INTENT})
    agents = [AgentRecord("one", "eng", "plain"), AgentRecord("two", "ci", "needed"), AgentRecord("top", "master", "")]
    return status.lane_rows(LEDGER, config, agents)


def shown(stats: str, state: str) -> dict[str, Any]:
    """The lane rows these page scripts draw with a swarm and without one, empty when they do not run."""
    if PLACED not in page.function_of(stats, "renderStats"):
        return {}
    bound = json.dumps({"swarm_lanes": COUNTED})
    parts = [page.function_of(state, "swarmLane"), page.function_of(stats, "laneRows")]
    return page.played(f"{STANDINS}let swarm = {bound};\n" + "\n".join(parts) + PLAY)


def answers() -> bool:
    """Whether the installed status counts the lanes and the installed page shows them."""
    stats, state = ((page.MODULES / name).read_text(encoding="utf-8") for name in ("stats.js", "state.js"))
    return counts() == COUNTED and shown(stats, state) == SHOWN
