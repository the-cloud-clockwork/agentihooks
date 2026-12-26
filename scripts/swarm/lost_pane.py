"""A master whose launcher died: its pane closed, its process and so its live name ran on, and no check for an empty
seat saw it. Only what herdr answers counts: a server that is down, slow or another one tells nothing about a pane."""

import os
import subprocess
from dataclasses import replace
from pathlib import Path
from typing import Any, cast

from hooks.proc import Process
from scripts import herdr_host, terminate_agent
from scripts.gates import quiet
from scripts.swarm import elapsed, live_binding, operator_grace
from scripts.swarm import runtime as runtime_module
from scripts.swarm import tick_master as tick_master_module
from scripts.swarm.health import activity as activity_module
from scripts.swarm.store import AgentRecord, RedisStore

SINCE = "pane-gone-since"
STARTER = "master without a pane"
ENDED = "ended {name}: its process ran on after its pane was gone"
runtime: Any = runtime_module
tick_master: Any = tick_master_module
activity: Any = activity_module


def orphan(agent: AgentRecord) -> Process | None:
    """The process of ``agent`` on this host once herdr says the pane it was started in is gone and no other pane holds
    its name, else None. An agent recorded with no pane, or whose name a second process carries, is never one."""
    if not agent.pane_id or live_binding.managed(agent) or _carrying(agent.name) != 1:
        return None
    found: Process | None = runtime._pane_process(agent)
    if found is None or not _lacks("pane", agent.pane_id):
        return None
    return found if _lacks("agent", herdr_host.agent_name(agent.name)) else None


def _carrying(name: str) -> int:
    """How many agent processes on this host carry ``name``."""
    listed: list[terminate_agent.Session] = cast(Any, terminate_agent).sessions()
    return [session.name for session in listed].count(name)


def _lacks(kind: str, target: str) -> bool:
    """Whether herdr answers that it holds no such pane or agent; False when it holds it or does not answer."""
    try:
        runtime.herdr_call([kind, "get", target])
    except herdr_host.HerdrError as exc:
        return "not found" in str(exc)
    except subprocess.TimeoutExpired:
        return False
    return False


def holds(store: RedisStore, slug: str, agent: AgentRecord, now_ms: int) -> bool:
    """Whether a tool call, a declared wait or the operator keeps the live master ``agent`` from being ended."""
    return (
        bool(activity.open_calls(slug, agent.name))
        or quiet.declared_wait(store.redis, slug, agent.name, now_ms)
        or operator_grace.keeps(store, slug, agent, True, now_ms)
    )


def due(store: RedisStore, slug: str, agent: AgentRecord, now_ms: int) -> bool:
    """Whether the live master ``agent`` has been without its pane for the minutes the outage pass waits and nothing
    holds it. A pass that finds the pane, or no answer, starts the minutes again."""
    key = store.key(slug, SINCE, agent.name)
    if orphan(agent) is None:
        store.redis.delete(key)
        return False
    store.redis.set(key, now_ms, nx=True, ex=elapsed.DAY_S)
    raw: str | None = store.redis.get(key)
    limit_ms: float = tick_master.down_minutes(os.environ) * elapsed.PASS_MS
    return now_ms - int(raw or now_ms) >= limit_ms and not holds(store, slug, agent, now_ms)


def ended(agent: AgentRecord, calls: Any, homes: list[Path]) -> bool:
    """End the process left over of ``agent``, the one ``orphan`` finds, with its session kept: True only once no
    process carries the name, because a retire that finds no process to end answers True too."""
    left = orphan(agent)
    if left is None:
        return False
    decision: dict[str, Any] = cast(Any, agent).profile_decision
    recorded: dict[str, Any] = decision.get("validation") or {}
    aimed = replace(agent, profile_decision={**decision, "validation": {**recorded, "pid": left.pid}})
    return bool(calls.retire(aimed, homes=homes)) and _carrying(agent.name) == 0
