from dataclasses import asdict
from typing import Any

from scripts.routing.slots import Slot
from scripts.swarm import autoscale, capacity
from scripts.swarm.store import SwarmConfig

JOB = "scripts.tick.quota_compute.compute"
FIELDS = frozenset(
    {
        "configured",
        "busy",
        "shared",
        "observations",
        "seats",
        "harnesses",
        "demand",
        "urgent",
        "requirements",
        "accounts",
        "warned",
    }
)


def snapshot(
    config: SwarmConfig,
    observations: list[capacity.Account],
    agents: list[Any],
    demand: dict[str, Any] | None,
    requirements: dict[str, Any] | None,
    accounts: dict[str, Any] | None,
    warned: dict[tuple[str, str], str],
) -> dict[str, Any]:
    return {
        "configured": capacity._configured(config),
        "busy": capacity._busy(agents),
        "shared": capacity._shared(agents),
        "observations": [capacity.record(row) for row in observations],
        "seats": [asdict(seat) for seat in capacity._worker_seats(config, observations, agents, warned)],
        "harnesses": {lane: list(capacity._harnesses(config, lane)) for lane in capacity.LANES},
        "demand": None if demand is None else {lane: demand.get(lane, 0) for lane in capacity.LANES},
        "urgent": autoscale.urgent_counts(demand),
        "requirements": None
        if requirements is None
        else {lane: [list(option) for option in options] for lane, options in requirements.items()},
        "accounts": None
        if accounts is None
        else {
            lane: {index: [list(pair) for pair in sorted(allowed)] for index, allowed in indices.items()}
            for lane, indices in accounts.items()
        },
        "warned": [[harness, name, window] for (harness, name), window in warned.items()],
    }


def plain(value: Any) -> None:
    if type(value) is dict:
        for key, item in value.items():
            if type(key) not in {str, int}:
                raise ValueError("quota snapshot keys")
            plain(item)
    elif type(value) is list:
        for item in value:
            plain(item)
    elif type(value) not in {str, int, float, bool, type(None)}:
        raise ValueError("quota snapshot values")


def compute(found: dict[str, Any]) -> dict[str, Any]:
    if set(found) != FIELDS:
        raise ValueError("quota snapshot fields")
    plain(found)
    configured, busy, demand = found["configured"], found["busy"], found["demand"]
    effective = {lane: min(configured[lane], busy[lane]) for lane in capacity.LANES}
    limits = {
        lane: min(configured[lane], busy[lane] + demand.get(lane, 0)) if demand is not None else configured[lane]
        for lane in capacity.LANES
    }
    observations = [capacity.Account(**row) for row in found["observations"]]
    warned = {(harness, name): window for harness, name, window in found["warned"]}
    placeable = capacity._placeable(capacity._open(observations, warned))
    options = (
        {lane: found["requirements"].get(lane, []) for lane in capacity.LANES}
        if found["requirements"]
        else {lane: [found["harnesses"][lane]] * limits[lane] for lane in capacity.LANES}
    )
    accounts = (
        None
        if found["accounts"] is None
        else {
            lane: {index: {tuple(pair) for pair in allowed} for index, allowed in indices.items()}
            for lane, indices in found["accounts"].items()
        }
    )
    allocation, placements = capacity._allocate(
        None,
        capacity.LaneCounts(effective, limits, found["urgent"]),
        [Slot(**seat) for seat in found["seats"]],
        options,
        accounts,
        shared=dict(found["shared"]),
    )
    restricted = sorted({row.state.lower() for row in observations if row.state != "OPEN" and row.kind != capacity.API})
    idle = [lane for lane in capacity.LANES if effective[lane] == limits[lane] < configured[lane]]
    reason = capacity._without_work(idle)
    reason += "accounts have quota" if not restricted else "accounts are " + ", ".join(restricted)
    reason += f"; Claude has {placeable['claude']} free seats and Codex has {placeable['codex']} free seats"
    reason += "".join(f", {harness} {name} {capacity.warning(window)}" for (harness, name), window in warned.items())
    reason += "".join(capacity._api_reason(row) for row in observations if row.kind == capacity.API)
    return {
        "configured": configured,
        "effective": effective,
        "placeable": placeable,
        "reason": reason,
        "accounts": [capacity.record(row) for row in observations],
        "allocation": allocation,
        "placements": placements,
    }
