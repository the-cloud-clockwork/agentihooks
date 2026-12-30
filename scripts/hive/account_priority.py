from collections.abc import Mapping
from dataclasses import asdict
from typing import Any

from scripts import seat_priority as p


def waits(value: dict[str, Any]) -> tuple[p.Wait, ...]:
    return tuple(
        p.Wait(p.Request(**row["request"]), row["since"], row["reason"]) for row in value.get("waits", {}).values()
    )


def remember(value: dict[str, Any], hive: str, execution: str, request: p.Request, reason: str, now: int) -> None:
    rows = value.setdefault("waits", {})
    since = rows.get(request.identity, {}).get("since", now)
    rows[request.identity] = {**asdict(p.Wait(request, since, reason)), "hive": hive, "execution": execution}


def judge(
    value: dict[str, Any],
    hive: str,
    execution: str,
    request: p.Request,
    room: p.Room,
    now: int,
) -> p.Decision:
    result = p.decide(request, p.Room(room.resource, room.limit, room.taken, room.own, waits(value)))
    if not result.allowed:
        remember(value, hive, execution, request, result.reason, now)
    return result


def forget(
    value: dict[str, Any],
    hive: str,
    execution: str,
    request: p.Request | None = None,
    *,
    previous: str = "",
) -> None:
    rows = value.get("waits", {})
    for owner, row in list(rows.items()):
        matches = (
            owner == request.identity
            and (row["request"]["member"] == request.member or bool(previous and row["execution"] == previous))
            if request is not None
            else row["hive"] == hive and row["execution"] == execution
        )
        if matches:
            del rows[owner]


def ended(value: dict[str, Any], hive: str, executions: dict[str, Any], terminal: frozenset[str]) -> None:
    for row in list(value.get("waits", {}).values()):
        if row["hive"] == hive and executions.get(row["execution"], {}).get("pane", {}).get("state") in terminal:
            forget(value, hive, row["execution"])


def identity(environ: Mapping[str, str]) -> p.Request:
    execution = environ["AGENTIHOOKS_SLOT_EXECUTION"]
    slug = environ.get("AGENTIHOOKS_SUCCESSOR_SWARM") or environ.get("AGENTIHOOKS_SWARM", "")
    return p.Request(
        environ.get("AGENTIHOOKS_SLOT_MEMBER") or (f"{slug}/{execution}" if slug else execution),
        environ.get("AGENTIHOOKS_SUCCESSOR_LANE") or environ.get("AGENTIHOOKS_SWARM_LANE", ""),
        environ.get("AGENTIHOOKS_PROFILE", ""),
        owner=environ.get("AGENTIHOOKS_SLOT_OWNER", ""),
    )
