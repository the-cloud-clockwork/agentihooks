from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, cast

from scripts.inbox.record_step import step
from scripts.inbox.record_store import Commands
from scripts.swarm.keyspace import ROOT

WAITS = f"{ROOT}:seat-priority:waits"
EMPTY_MS = 120_000
STALE_MS = 300_000


@dataclass(frozen=True)
class Request:
    slug: str
    name: str
    lane: str
    profile: str = ""
    hive: str = ""
    predecessor: str = ""
    required_hive: str = ""


@dataclass(frozen=True)
class Resource:
    key: str
    used: int
    maximum: int
    own: int = 0
    detail: str = ""


@dataclass(frozen=True)
class Candidate:
    name: str
    lane: str
    state: str
    since: int
    pushed: bool | None
    profile: str = ""
    task: str = ""
    slug: str = ""


@dataclass(frozen=True)
class Decision:
    allowed: bool
    reason: str = ""
    handover: Candidate | None = None
    overdue: bool = False


def rank(lane: str, profile: str = "") -> int:
    roles = {lane, *(part.strip().rsplit("/", 1)[-1] for part in profile.split(","))}
    return next((order for order, role in enumerate(("master", "expert", "slave")) if role in roles), 3)


def _identity(request: Request, resource: str) -> str:
    return json.dumps([request.slug, request.name, resource], separators=(",", ":"))


def _decide(
    waits: dict[str, Any], request: Request, resource: Resource, now_ms: int, candidates: Sequence[Candidate]
) -> Decision:
    identity = _identity(request, resource.key)
    stale = [name for name, row in waits.items() if now_ms - row["seen"] > STALE_MS]
    for name in stale:
        del waits[name]
    order = rank(request.lane, request.profile)
    current: dict[str, Any] = waits.get(identity, {})
    higher = [
        row
        for name, row in waits.items()
        if name != identity and row["resource"] == resource.key and row["rank"] < order
    ]
    reason = ""
    if request.required_hive and request.hive != request.required_hive:
        reason = f"lineage requires hive {request.required_hive}; offered {request.hive}"
    elif higher:
        ahead = min(higher, key=lambda row: (row["rank"], row["since"], row["name"]))
        reason = f"waiting {ahead['lane']} {ahead['name']} has priority on {resource.key}: {ahead['reason']}"
    elif resource.maximum <= 0 or resource.used - min(resource.own, resource.used) >= resource.maximum:
        reason = resource.detail or f"{resource.key}: {resource.used} of {resource.maximum} places held"
    if not reason:
        if current:
            current["seen"] = now_ms
        return Decision(True)
    ours = [row for row in waits.values() if row["slug"] == request.slug and row["name"] == request.name]
    since = min((row["since"] for row in ours), default=now_ms)
    overdue = order <= 1 and now_ms - since >= EMPTY_MS and not any(row.get("notified") for row in ours)
    eligible = [
        candidate
        for candidate in candidates
        if order <= 1
        and rank(candidate.lane, candidate.profile) > order
        and candidate.state in ("idle", "waiting")
        and candidate.pushed is True
        and candidate.name not in (request.name, request.predecessor)
    ]
    victim = (
        min(eligible, key=lambda row: (-rank(row.lane, row.profile), row.since, row.name))
        if eligible and not current.get("asked")
        else None
    )
    waits[identity] = {
        "slug": request.slug,
        "name": request.name,
        "lane": request.lane,
        "rank": order,
        "resource": resource.key,
        "since": since,
        "seen": now_ms,
        "reason": reason,
        "notified": current.get("notified", False) or overdue,
        "asked": current.get("asked", "") or (victim.name if victim else ""),
    }
    return Decision(False, reason, victim, overdue)


def decide(
    redis: Any,
    request: Request,
    resource: Resource,
    *,
    now_ms: int,
    candidates: Sequence[Candidate] = (),
) -> Decision:
    if isinstance(redis, dict):
        waits = cast(dict[str, Any], redis).get("priority_waits", {})
        result = _decide(waits, request, resource, now_ms, candidates)
        if waits:
            redis["priority_waits"] = waits
        return result

    def body(commands: Commands) -> tuple[bool, str, str, bool]:
        raw = commands.hgetall(WAITS)
        waits = {name: json.loads(value) for name, value in raw.items()}
        result = _decide(waits, request, resource, now_ms, candidates)
        removed = set(raw) - set(waits)
        if removed:
            commands.hdel(WAITS, *removed)
        for name, row in waits.items():
            encoded = json.dumps(row)
            if raw.get(name) != encoded:
                commands.hset(WAITS, name, encoded)
        return result.allowed, result.reason, result.handover.name if result.handover else "", result.overdue

    allowed, reason, victim, overdue = body(redis) if isinstance(redis, Commands) else step(redis, body, (WAITS,))
    chosen = next((candidate for candidate in candidates if candidate.name == victim), None)
    return Decision(allowed, reason, chosen, overdue)


def clear(redis: Any, request: Request, resource_key: str = "") -> None:
    def matching(row: dict[str, Any]) -> bool:
        return (
            row["slug"] == request.slug
            and row["name"] == request.name
            and (not resource_key or row["resource"] == resource_key)
        )

    if isinstance(redis, dict):
        waits = cast(dict[str, dict[str, Any]], cast(dict[str, Any], redis).setdefault("priority_waits", {}))
        for name in [name for name, row in waits.items() if matching(row)]:
            del waits[name]
        return

    def body(commands: Commands) -> None:
        names = [name for name, raw in commands.hgetall(WAITS).items() if matching(json.loads(raw))]
        if names:
            commands.hdel(WAITS, *names)

    step(redis, body, (WAITS,))


def recorded(redis: Any, member: str, hive: str = "", lane: str = "eng", profile: str = "") -> Request:
    from scripts.swarm.store import RedisStore

    slug, _, name = member.partition("/")
    name = name.split("/", 1)[0] if name else slug
    if "/" not in member:
        slug = ""
    record = next(iter(RedisStore(redis).agents_named(slug, (name,))), None) if slug else None
    return Request(slug, name, record.lane if record else lane, record.profile if record else profile, hive)


def tell(redis: Any, request: Request, decision: Decision) -> None:
    from scripts.inbox.store import InboxStore

    inbox = InboxStore(redis)
    if decision.handover is not None:
        victim = decision.handover
        inbox.send(
            "swarm",
            victim.name,
            f"Hand over your waiting or idle seat for {request.lane} {request.name}. Push any work before handing over.",
            task=victim.task,
        )
    if decision.overdue:
        inbox.send(
            "swarm",
            f"master@{request.slug}",
            f"The {request.lane} seat {request.name} has been empty for two minutes: {decision.reason}",
        )


def hive_resource(redis: Any, request: Request, now_ms: int) -> Resource:
    from scripts.hive import admission, headroom, registry, reports
    from scripts.swarm import agent_lists, readiness
    from scripts.swarm.store import RedisStore

    store = RedisStore(redis)
    hive = request.hive or readiness.ROOT
    registered = registry.show(redis, hive) or {}
    cap = registered.get("max_agents")
    listed = agent_lists.everywhere(store.slugs(), store.execution_registry.agents)
    members = {
        f"{slug}/{agent.name}"
        for slug, agents in listed.rows.items()
        for agent in agents
        if (agent.hive or readiness.ROOT) == hive and agent.state not in ("finished", "ended")
    }
    pending = set(redis.zrangebyscore(admission.key(hive), now_ms, "+inf"))
    pending = {
        name for name in pending if not any(name == member or name.startswith(member + "/") for member in members)
    }
    reading = cast(dict[str, Any] | None, getattr(headroom, "read")(redis, hive, now_ms))
    used = len(members) + len(pending) + agent_lists.unlisted(redis, hive, listed, cap or 0)
    if hive == readiness.ROOT:
        used = max(used, reports.sessions_on(store, hive, reading) + len(pending))
    if cap is None:
        cap = used + admission.room(reading).room
    own = sum(
        name == f"{request.slug}/{identity}" or name.startswith(f"{request.slug}/{identity}/")
        for name in members | pending
        for identity in (request.name, request.predecessor)
        if identity
    )
    return Resource(f"hive:{hive}", used, cap, min(1, own))
