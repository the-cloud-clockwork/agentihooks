from dataclasses import fields
from typing import Any, cast

from scripts import session_bands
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
    found = capacity.numeric_inputs(config, observations, agents, demand, requirements, accounts, warned)
    validate(found)
    return found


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


def _mapping(value: Any, keys: frozenset[str]) -> dict[str, Any]:
    if type(value) is not dict or not set(cast(dict[str, Any], value)).issubset(keys):
        raise ValueError("quota snapshot mapping")
    return cast(dict[str, Any], value)


def _list(value: Any) -> list[Any]:
    if type(value) is not list:
        raise ValueError("quota snapshot list")
    return cast(list[Any], value)


def _strings(value: Any) -> list[str]:
    items = _list(value)
    if any(type(item) is not str for item in items):
        raise ValueError("quota snapshot policy")
    return cast(list[str], items)


def _counts(value: Any, keys: frozenset[str]) -> None:
    if any(type(item) not in {int, float} for item in _mapping(value, keys).values()):
        raise ValueError("quota snapshot counts")


def _records(value: Any, keys: frozenset[str]) -> None:
    for row in _list(value):
        if any(type(item) not in {str, int, float, bool, type(None)} for item in _mapping(row, keys).values()):
            raise ValueError("quota snapshot record")


def _requirements(value: Any) -> None:
    if value is None:
        return
    for options in _mapping(value, frozenset(capacity.LANES)).values():
        for option in _list(options):
            _strings(option)


def _accounts(value: Any) -> None:
    if value is None:
        return
    for indices in _mapping(value, frozenset(capacity.LANES)).values():
        if type(indices) is not dict or any(type(index) is not int for index in cast(dict[Any, Any], indices)):
            raise ValueError("quota snapshot indices")
        for allowed in cast(dict[int, Any], indices).values():
            for pair in _list(allowed):
                if len(_strings(pair)) != 2:
                    raise ValueError("quota snapshot account")


def validate(found: dict[str, Any]) -> None:
    if frozenset(found) != FIELDS:
        raise ValueError("quota snapshot fields")
    plain(found)
    lanes = frozenset(capacity.LANES)
    for field in ("configured", "busy", "urgent"):
        _counts(found[field], lanes)
    _counts(found["shared"], frozenset({"claude", "codex"}))
    if found["demand"] is not None:
        _counts(found["demand"], lanes)
    _records(found["observations"], frozenset(field.name for field in fields(capacity.Account)))
    _records(found["seats"], frozenset(field.name for field in fields(session_bands.Seat)))
    for options in _mapping(found["harnesses"], lanes).values():
        _strings(options)
    _requirements(found["requirements"])
    _accounts(found["accounts"])
    for warned in _list(found["warned"]):
        if len(_strings(warned)) != 3:
            raise ValueError("quota snapshot warning")


def compute(found: dict[str, Any]) -> dict[str, Any]:
    validate(found)
    return capacity.numeric_decision({**found, "warned": []})
