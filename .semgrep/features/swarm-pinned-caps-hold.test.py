from typing import Any

from scripts.swarm import plan_cap_floor


def autoscaled(config: Any, decision: dict[str, Any], demand: dict[str, int]) -> dict[str, int]:
    # ok: feature-swarm-pinned-caps-hold
    return plan_cap_floor.held(config, plan_cap_floor.ceilings(decision["ceilings"], demand), demand)


def unbounded(decision: dict[str, Any], demand: dict[str, int]) -> dict[str, int]:
    # ruleid: feature-swarm-pinned-caps-hold
    return plan_cap_floor.ceilings(decision["ceilings"], demand)
