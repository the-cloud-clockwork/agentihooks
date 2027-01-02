from __future__ import annotations

import hashlib
import subprocess
import sys
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any, cast

from scripts.hive import machine, registry
from scripts.hive.auth import HiveError
from scripts.swarm.store import AgentRecord, RedisStore
from scripts.swarm_v2.herdr.hive_view import Agent

ENDED = frozenset({"finished", "ended", "dead", "stopped", "handed_off"})
Read = Callable[[str], list[dict[str, Any]]]


def reason(failed: Exception) -> str:
    return str(failed) if isinstance(failed, HiveError) else type(failed).__name__


def identity(slug: str, agent: AgentRecord) -> str:
    life = agent.execution_id or f"{agent.name}/{agent.started_at}"
    return hashlib.sha256(f"{slug}/{life}/{agent.generation}".encode()).hexdigest()


def collect(
    store: RedisStore, hive_code: str, read: Read, targets: dict[str, str], now_ms: int
) -> tuple[list[Agent], set[str]]:
    hive = next((hive for hive in registry.hives(store.redis) if hive["name"] == hive_code), None)
    if hive is None:
        raise HiveError("the hive code is absent from the registry")
    members = hive.get("members", {})
    live = registry.live_members(hive, now_ms)
    rows = [
        (slug, agent)
        for slug in store.slugs()
        for agent in store.agents(slug)
        if agent.hive in {hive["id"], hive_code} and agent.state not in ENDED
    ]
    endpoints: dict[str, str] = {}
    held: set[str] = set()
    pending: list[tuple[str, AgentRecord, str]] = []
    for slug, agent in rows:
        member = agent.member
        target = machine.terminal_target(
            targets.get(member)
            or targets.get(machine.pod_ordinal(member) or "")
            or members.get(member, {}).get("terminal_target")
        )
        key = identity(slug, agent)
        if member not in live or not target or not agent.pane_id:
            held.add(key)
            continue
        endpoints[member] = target
        pending.append((key, agent, member))

    def inspect(item: tuple[str, str]) -> tuple[str, list[dict[str, Any]] | None]:
        member, target = item
        try:
            return member, read(target)
        except (HiveError, OSError, ValueError, subprocess.SubprocessError) as failed:
            print(f"hive worker {member} not read: {reason(failed)}", file=sys.stderr, flush=True)
            return member, None

    with ThreadPoolExecutor(max_workers=4) as pool:
        snapshots = dict(pool.map(inspect, endpoints.items()))
    result: list[Agent] = []
    for key, agent, member in pending:
        panes = snapshots[member]
        if panes is None:
            held.add(key)
            continue
        pane = next((pane for pane in panes if pane["pane_id"] == agent.pane_id), None)
        if pane is None or not pane.get("terminal_id") or not pane.get("agent"):
            continue
        session = cast(dict[str, Any], pane.get("agent_session") or {})
        if agent.conversation_id and session.get("kind") == "id" and session.get("value") != agent.conversation_id:
            continue
        state = "waiting" if agent.state == "waiting" else pane.get("agent_status", "unknown")
        observed_kind = str(pane["agent"])
        kind = {"cx": "codex", "cc": "claude"}.get(observed_kind, observed_kind)
        result.append(Agent(key, agent.name, member, endpoints[member], pane["terminal_id"], kind, state))
    return result, held
