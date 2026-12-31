from __future__ import annotations

import json
from dataclasses import asdict, dataclass, replace
from typing import TYPE_CHECKING, Any, cast

from hooks.context.agent_class import of_agent
from scripts.inbox.record_step import step

if TYPE_CHECKING:
    from scripts.inbox.record_client import StoreClient
    from scripts.inbox.record_store import Commands

ORDER = {"master": 0, "expert": 1, "slave": 2}


@dataclass(frozen=True)
class Request:
    member: str
    lane: str = ""
    profile: str = ""
    hive: str = ""
    owner: str = ""

    @property
    def identity(self) -> str:
        return self.owner or self.member

    @property
    def rank(self) -> int:
        return ORDER.get(of_agent(self.lane, self.profile), 3)

    def applies_to(self, resource: str) -> bool:
        return not self.hive or not resource.startswith("hive:") or resource == f"hive:{self.hive}"


@dataclass(frozen=True)
class Wait:
    request: Request
    since: int
    reason: str
    limit: int | None = None


@dataclass(frozen=True)
class Room:
    resource: str
    limit: int
    taken: int
    own: int = 0
    waits: tuple[Wait, ...] = ()


@dataclass(frozen=True)
class Decision:
    allowed: bool
    reason: str = ""


def decide(request: Request, room: Room) -> Decision:
    if not request.applies_to(room.resource):
        return Decision(False, f"request belongs to hive {request.hive}")
    taken = max(0, room.taken - room.own)
    workstation_slave = of_agent(request.lane, request.profile) == "slave" and room.resource == "hive:root"
    if taken >= room.limit and not workstation_slave:
        return Decision(False, f"{taken} of {room.limit} places on {room.resource}")
    ahead = [
        wait
        for wait in room.waits
        if of_agent(wait.request.lane, wait.request.profile) != "expert"
        and wait.request.applies_to(room.resource)
        and wait.request.identity != request.identity
        and wait.request.rank < request.rank
    ]
    if ahead and taken + len({wait.request.identity for wait in ahead}) >= room.limit:
        first = min(ahead, key=lambda wait: (wait.request.rank, wait.since, wait.request.member))
        kind = of_agent(first.request.lane, first.request.profile)
        return Decision(False, f"place kept for waiting {kind} {first.request.member} on {room.resource}")
    return Decision(True)


def key(resource: str) -> str:
    return f"swarm:seat-priority:waiting:{resource}"


def owner_key(owner: str) -> str:
    return f"swarm:seat-priority:owner:{owner}"


def wait_keys(request: Request, resource: str) -> tuple[str, str]:
    return key(resource), owner_key(request.identity)


def _read(commands: Commands, resource: str) -> tuple[Wait, ...]:
    rows = cast(dict[str, str], commands.hgetall(key(resource)))
    waits: list[Wait] = []
    for raw in rows.values():
        row: dict[str, Any] = json.loads(raw)
        waits.append(Wait(Request(**row["request"]), int(row["since"]), str(row["reason"]), row.get("limit")))
    return tuple(waits)


def _remember(commands: Commands, resource: str, request: Request, reason: str, limit: int | None = None) -> None:
    if not request.applies_to(resource):
        index = owner_key(request.identity)
        if commands.hget(index, resource) == request.member:
            commands.hdel(key(resource), request.identity)
            commands.hdel(index, resource)
            if not commands.hgetall(index):
                commands.delete(index)
        return
    previous = next((wait for wait in _read(commands, resource) if wait.request.identity == request.identity), None)
    wait = Wait(request, previous.since if previous is not None else commands.now_ms(), reason, limit)
    row = asdict(wait)
    if limit is None:
        row.pop("limit")
    commands.hset(key(resource), request.identity, json.dumps(row))
    commands.hset(owner_key(request.identity), resource, request.member)


def remember(redis: StoreClient, resource: str, request: Request, reason: str) -> None:
    def body(commands: Commands) -> None:
        _remember(commands, resource, request, reason)

    step(redis, body, wait_keys(request, resource))


def judge(commands: Commands, request: Request, room: Room, *, remember_wait: bool = True) -> Decision:
    result = decide(request, replace(room, waits=(*room.waits, *_read(commands, room.resource))))
    if not result.allowed and remember_wait:
        _remember(commands, room.resource, request, result.reason, room.limit)
    return result


def check(redis: StoreClient, request: Request, room: Room, *, dry_run: bool = False) -> Decision:
    def body(commands: Commands) -> Decision:
        if dry_run:
            return decide(request, replace(room, waits=(*room.waits, *_read(commands, room.resource))))
        return judge(commands, request, room)

    return step(redis, body, wait_keys(request, room.resource))


def forget(redis: StoreClient, resource: str, member: str, *, expected_member: str = "") -> None:
    index = owner_key(member)

    def body(commands: Commands) -> None:
        if expected_member and commands.hget(index, resource) != expected_member:
            return
        commands.hdel(key(resource), member)
        commands.hdel(index, resource)
        if not commands.hgetall(index):
            commands.delete(index)

    step(redis, body, (key(resource), index))


def forget_owner(redis: StoreClient, owner: str, *, member: str = "", known: tuple[str, ...] = ()) -> None:
    index = owner_key(owner)
    while True:
        indexed = cast(dict[str, str], redis.hgetall(index))
        resources = tuple(dict.fromkeys((*known, *indexed)))
        if not resources:
            return

        def body(commands: Commands) -> bool:
            if commands.hgetall(index) != indexed:
                return False
            for resource in resources:
                if member and indexed.get(resource) != member:
                    continue
                commands.hdel(key(resource), owner)
                commands.hdel(index, resource)
            if not commands.hgetall(index):
                commands.delete(index)
            return True

        if step(redis, body, (index, *(key(resource) for resource in resources))):
            return


def waiting(redis: StoreClient, resource: str) -> tuple[Wait, ...]:
    def body(commands: Commands) -> tuple[Wait, ...]:
        return _read(commands, resource)

    return step(redis, body, (key(resource),))


def pending(redis: StoreClient) -> list[tuple[str, Wait]]:
    prefix = key("")
    return [
        (found[len(prefix) :], wait)
        for found in redis.scan_iter(match=key("*"))
        for wait in waiting(redis, found[len(prefix) :])
    ]
