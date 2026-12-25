"""Which pod of a hive may act on an agent. The pods of one hive share its id, its orders and its stops, so each asks here
before it stops, wakes or resumes an agent. While the pod identity switch is off every answer is the one of a hive with a
single pod."""

import json
from collections.abc import Callable, Mapping
from typing import Any

from scripts.hive import pod_identity, registry


def field(member: str) -> dict[str, str]:
    """The field that names ``member`` in a claim, a start or a stop; no field for no pod or while the switch is off."""
    return {pod_identity.FIELD: member} if member and pod_identity.enabled() else {}


def asked(kept: Mapping[str, Any], request: Mapping[str, Any]) -> bool:
    """Whether the pod in ``request`` is the one ``kept`` was written for, or its hive where ``kept`` names no pod."""
    return kept["hive"] == request["hive"] and pod_identity.named(kept) in ("", pod_identity.named(request))


def siblings(redis: Any, hive: str) -> set[str]:
    """The other pods of the hive whose heartbeat is live; none without a store or while the switch is off."""
    if redis is None or not pod_identity.enabled():
        return set()
    record: dict[str, Any] = registry.show(redis, hive) or {}
    now, members = registry.wall_ms(), record.get("members", {})
    live = {pod for pod, entry in members.items() if now - entry["heartbeat_at"] <= registry.LIVE_MS}
    return live - {pod_identity.name()}


def alone(redis: Any, hive: str) -> bool:
    """Whether no other pod of the hive is live."""
    return not siblings(redis, hive)


def here(runtime: Any, name: str) -> bool:
    """Whether this pod runs the named agent."""
    found = runtime.find(name)
    return bool(found.ok and found.value is not None)


def elsewhere(redis: Any, hive: str, member: str, runtime: Any, name: str) -> bool:
    """Whether a live sibling pod owns the agent: the one its record names or, where it names none, whichever pod runs
    it, which is a sibling when this pod does not find it."""
    others = siblings(redis, hive)
    if member:
        return member in others
    return bool(others) and not here(runtime, name)


def fenced(redis: Any, hive: str) -> bool:
    """Whether an execution fenced on the hive still runs that is not recorded on a live sibling pod."""
    from scripts.swarm import master_move
    from scripts.swarm.store import RedisStore

    rows: dict[str, str] = redis.hgetall(master_move.fenced(hive))
    others = siblings(redis, hive) if rows else set[str]()
    if not others:
        return bool(rows)
    store = RedisStore(redis)
    agents = (store.execution_or_none(json.loads(raw)["slug"], execution) for execution, raw in rows.items())
    return any(agent is None or agent.member not in others for agent in agents)


def named_other(member: str) -> bool:
    """Whether a record names another pod than this one."""
    pod = pod_identity.name()
    return bool(pod and member and member != pod)


def runs(redis: Any, hive: str, member: str, found: Callable[[], bool]) -> bool:
    """Whether this pod reports on the agent: its record names this pod or, where it names none, this pod finds it or is
    the only one. Unlike ``elsewhere`` it leaves the agents of a dead pod to nobody."""
    if not pod_identity.enabled():
        return True
    return member == pod_identity.name() if member else alone(redis, hive) or found()
