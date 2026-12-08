from typing import Any, cast

from scripts.swarm import capacity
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
    return capacity.numeric_inputs(config, observations, agents, demand, requirements, accounts, warned)


def plain(value: Any) -> None:
    if type(value) is dict:
        for key, item in cast(dict[str, Any], value).items():
            if type(key) not in {str, int}:
                raise ValueError("quota snapshot keys")
            plain(item)
    elif type(value) is list:
        for item in cast(list[Any], value):
            plain(item)
    elif type(value) not in {str, int, float, bool, type(None)}:
        raise ValueError("quota snapshot values")


def compute(found: dict[str, Any]) -> dict[str, Any]:
    if frozenset(found) != FIELDS:
        raise ValueError("quota snapshot fields")
    plain(found)
    return capacity.numeric_decision(found)
