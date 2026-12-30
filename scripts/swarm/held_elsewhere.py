"""Keep a master or lane agent another hive runs live in a tick that cannot see that hive's panes or processes."""

import os
from dataclasses import replace
from typing import Any

from scripts.hive import reports
from scripts.swarm import idle
from scripts.swarm.store import MASTER, AgentRecord


def holders(store: Any) -> dict[str, set[str]]:
    """Each agent name every live hive report lists, with the hives that list it."""
    live: dict[str, dict[str, Any]] = reports.Reports(store.redis).live()  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    found: dict[str, set[str]] = {}
    for hive, report in live.items():
        names: list[str] = report.get("names", [])
        for name in names:
            found.setdefault(name, set()).add(hive)
    return found


def keep(slug: str, store: Any, agent: AgentRecord, listed: dict[str, set[str]], now_ms: int) -> bool:
    """Keep a master live unjudged, back from retiring, while another hive lists it and its own heartbeat is fresh."""
    from scripts.swarm.commands import hive_id

    target: dict[str, Any] = agent.runtime_target  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    if agent.lane != MASTER or target.get("host_id") or not listed.get(agent.name, set()) - {hive_id()}:
        return False
    beat: dict[str, Any] | None = idle.heartbeat(store.redis, slug, agent.name)  # pyright: ignore[reportUnknownMemberType]
    if beat is None or now_ms - beat["at"] > reports.LOST_MS:
        return False
    if agent.state == "retiring":
        store.put_agent(slug, replace(agent, state="working"))
    return True


def beating(slug: str, store: Any, agent: AgentRecord, now_ms: int) -> bool:
    from scripts.swarm import master_fallback, master_start

    if agent.lane != MASTER:
        return False
    beat = master_start.beat_at(store, slug, agent)
    if beat <= 0 or now_ms - beat >= master_fallback.minutes(os.environ) * 60_000:
        return False
    if agent.state == "retiring":
        store.put_agent(slug, replace(agent, state="working"))
    return True


def placed(slug: str, store: Any, agent: AgentRecord, now_ms: int) -> bool:
    """True for a lane agent placed on another hive whose own heartbeat is no older than the hive lost window."""
    from scripts.swarm.commands import hive_id

    if agent.lane == MASTER:
        return False

    target: dict[str, Any] = agent.runtime_target  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    other = reports.host(agent) or (not target and agent.hive and agent.hive != hive_id())
    if not other:
        return False
    beat: dict[str, Any] | None = idle.heartbeat(store.redis, slug, agent.name)  # pyright: ignore[reportUnknownMemberType]
    return beat is not None and now_ms - beat["at"] <= reports.LOST_MS


def unseen(slug: str, store: Any, agent: AgentRecord, fact: dict[str, Any], now_ms: int) -> bool:
    """Keep a placed lane agent live, back from retiring, when this tick reads no process for it."""
    missing = agent.lane == MASTER and not fact
    if (not missing and fact.get("process") is not False) or not placed(slug, store, agent, now_ms):
        return False
    if agent.state == "retiring":
        store.put_agent(slug, replace(agent, state="working"))
    return True
