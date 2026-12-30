"""Live check that the installed capacity decision keeps the lane limits of a manual swarm inside its max agents."""

from dataclasses import replace
from typing import Any, cast

LANE_CAPS = {"eng": 31, "ci": 30, "plan": 2, "review": 0}


def holds() -> bool:
    """Whether the limits of every lane add up to the total with one planner seat inside it, five agents over a total of
    four start nobody, and a swarm with no total keeps its lane caps."""
    from scripts.swarm import autoscale, capacity
    from scripts.swarm.store import AgentRecord, SwarmConfig

    swarm = SwarmConfig("probe", "/repo", 31, 30, max_plan=2, scaling="manual")
    accounts = [capacity.Account("claude", "probe", "OPEN", 0, 90, 90, 12)]
    demand = autoscale.Demand({"eng": 9, "ci": 9, "plan": 1}, {})

    def decided(total: int, agents: list[AgentRecord]) -> dict[str, Any]:
        inputs = capacity.ScaleInputs(accounts, agents, demand, lambda: None, {}, now_ms=1)
        held, _ = cast(Any, capacity).autoscaled(replace(swarm, max_agents=total), inputs)
        return capacity.numeric_decision(capacity.numeric_inputs(held, accounts, agents, demand, None, None, {}))

    limits = decided(4, [])["configured"]
    crowded = decided(4, [AgentRecord(f"eng-{number}", "eng", f"t{number}") for number in range(5)])
    return (
        sum(limits.values()) == 4
        and limits["plan"] == 1
        and not any(crowded["placements"].values())
        and decided(0, [])["configured"] == LANE_CAPS
    )
