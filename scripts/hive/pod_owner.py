"""Which pod of a hive may act on an agent. The pods of one hive share its id, its orders and its stops, so each asks here
before it stops, wakes or resumes an agent. While the pod identity switch is off every answer is the one of a hive with a
single pod."""

import json
from collections.abc import Callable, Mapping
from typing import Any

from scripts.hive import pod_identity, registry

WATCH_GAP_MS = registry.LIVE_MS // 2
QUIET: dict[tuple[str, str], tuple[int, int]] = {}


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


def one_place(redis: Any, hive: str, left: str = "") -> bool:
    """Whether the hive's record wants one pod and lists no more than one live beside ``left``, the pod that went quiet:
    a new pod there replaces the one before it and has its home, while a hive on its way to a pair has two."""
    record: dict[str, Any] = registry.show(redis, hive) or {}
    live = set(registry.live_members(record, registry.wall_ms())) - {left}
    return record.get(registry.WANTED) == 1 and len(live) <= 1


def took_over(redis: Any, hive: str) -> bool:
    """Whether this pod holds the one place of its hive and no pod before it is still live."""
    return one_place(redis, hive) and alone(redis, hive)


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


def gone(redis: Any, hive: str, pod: str) -> bool:
    """Whether the pod is gone and not only slow: for ``reports.LOST_MS`` on end this pod saw neither its heartbeat nor
    a headroom reading of it, which a pod held in a long beat still writes. ``QUIET`` keeps since when it sees
    no sign of a pod and when it last looked, because a gap in the watch starts the count again."""
    from scripts.hive import headroom, parts, reports

    now = registry.wall_ms()
    measured = parts.read(redis, headroom.key(hive), pod)
    if pod in siblings(redis, hive) or (measured and now - measured["measured_at"] <= registry.LIVE_MS):
        QUIET.pop((hive, pod), None)
        return False
    since, seen = QUIET.get((hive, pod), (now, now))
    since = now if now - seen > WATCH_GAP_MS else since
    QUIET[hive, pod] = since, now
    return now - since >= reports.LOST_MS


def nowhere(redis: Any, hive: str, slug: str, agent: Any, runtime: Any) -> bool:
    """Whether a fenced agent no live sibling owns runs nowhere, ending it where this pod can. This pod sees no process
    of another one, so what its runtime answers for an agent recorded there proves nothing: that agent runs nowhere
    once its pod is gone and its own hooks are as quiet. The processes of this pod's earlier life ended with it, so
    there only what runs under the agent's name now is left to end."""
    from scripts.hive import reports
    from scripts.swarm import idle
    from scripts.swarm_v2.runtime.base import Unqualified

    if named_other(agent.member) and not here(runtime, agent.name):
        beat: dict[str, Any] | None = idle.heartbeat(redis, slug, agent.name)
        quiet = beat is None or registry.wall_ms() - beat["at"] >= reports.LOST_MS
        return gone(redis, hive, agent.member) and quiet
    ended = runtime.terminate(agent)
    former = bool(agent.member) and agent.member == pod_identity.name()
    if former and ended.value is Unqualified.FOREIGN_NAMESPACE:
        ended = runtime.reap(agent.name)
    return bool(ended.ok)


def runs(redis: Any, hive: str, member: str, found: Callable[[], bool]) -> bool:
    """Whether this pod reports on the agent: its record names this pod or, where it names none, this pod finds it or is
    the only one. Unlike ``elsewhere`` it leaves the agents of a dead pod to nobody."""
    if not pod_identity.enabled():
        return True
    return member == pod_identity.name() if member else alone(redis, hive) or found()
