"""A master whose launcher died: its pane closed, its process and so its live name ran on, and no check for an empty
seat saw it. Only what herdr answers counts: a server that is down, slow or another one tells nothing about a pane."""

import os
import subprocess
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from hooks.proc import Process
from scripts import herdr_host, terminate_agent
from scripts.gates import quiet
from scripts.swarm import elapsed, live_binding, operator_grace
from scripts.swarm import runtime as runtime_module
from scripts.swarm import tick_master as tick_master_module
from scripts.swarm.health import activity as activity_module
from scripts.swarm.store import AgentRecord, RedisStore

if TYPE_CHECKING:
    from scripts.hive.orders import CommandOrder

SINCE = "pane-gone-since"
STARTER = "master without a pane"
ENDED = "ended {name}: its process ran on after its pane was gone"
ORDERED = "ordered {name} resumed on its hive: its process ran on after its pane was gone"
UNRESUMED = "could not resume {name} on its hive, retrying next tick: {why}"
KEPT = "its hive keeps it running"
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
    return bool(activity.open_calls(slug, agent.name)) or _spoken_for(store, slug, agent, now_ms)


def _spoken_for(store: RedisStore, slug: str, agent: AgentRecord, now_ms: int) -> bool:
    """Whether a declared wait or the operator keeps the live master ``agent``, which every hive can read."""
    return quiet.declared_wait(store.redis, slug, agent.name, now_ms) or operator_grace.keeps(
        store, slug, agent, True, now_ms
    )


def due(store: RedisStore, slug: str, agent: AgentRecord, now_ms: int) -> bool:
    """Whether the live master ``agent`` has been without its pane for the minutes the outage pass waits and nothing
    holds it. A pass that finds the pane, or no answer, starts the minutes again."""
    if orphan(agent) is None:
        found(store, slug, agent)
        return False
    return _waited(store, slug, agent, now_ms) and not holds(store, slug, agent, now_ms)


def found(store: RedisStore, slug: str, agent: AgentRecord) -> None:
    """Start the minutes of ``agent`` again: a pass found its pane, or got no answer."""
    store.redis.delete(store.key(slug, SINCE, agent.name))


def _waited(store: RedisStore, slug: str, agent: AgentRecord, now_ms: int) -> bool:
    """Whether every pass of the minutes the outage pass waits, this one included, found ``agent`` without its pane."""
    key = store.key(slug, SINCE, agent.name)
    store.redis.set(key, now_ms, nx=True, ex=elapsed.DAY_S)
    raw: str | None = store.redis.get(key)
    limit_ms: float = tick_master.down_minutes(os.environ) * elapsed.PASS_MS
    return now_ms - int(raw or now_ms) >= limit_ms


def away(store: RedisStore, slug: str, agent: AgentRecord, now_ms: int) -> list[str] | None:
    """The actions on a master whose own hive, another one, reports its pane gone; None when that hive reports no
    process of it either and is not reopening it, so nothing of it is left to keep. No report keeps it. Once the minutes are over its hive
    gets one resume order per launch and judges the master as this host judges its own; an order it has not answered
    keeps the seat, and an answer that ended nobody is asked again."""
    from scripts.hive import reports
    from scripts.hive.orders import DONE, Orders

    hive, orders, order = reports.host(agent), Orders(store.redis), _resume_order(slug, agent)
    report = reports.judged(reports.Reports(store.redis).read(hive), agent)
    if report is None:
        return []
    ack = orders.command_ack(hive, order.id)
    ordered = bool(store.redis.hexists(orders.command_receipt(hive, order.id), "sent"))
    if ordered and (ack is None or ack.status == DONE):
        return []
    if ack is not None:
        orders.forget(hive, order.id)
    if agent.name not in report.get("names", []):
        return None
    if ack is not None and ack.failure != KEPT:
        return [UNRESUMED.format(name=agent.name, why=ack.failure)]
    if not _waited(store, slug, agent, now_ms) or _spoken_for(store, slug, agent, now_ms):
        return []
    orders.command(hive, order)
    return [] if ack is not None else [ORDERED.format(name=agent.name)]


def _resume_order(slug: str, agent: AgentRecord) -> "CommandOrder":
    """The order that reopens ``agent`` on its hive, one per launch of its record."""
    from scripts.hive.orders import CommandOrder
    from scripts.swarm.dead_resume import RESUME_TEXT

    execution, generation, launched = agent.execution_id, agent.generation, agent.launched_at
    order_id = f"resume:{execution}:{generation}:{launched}"
    return CommandOrder(
        order_id, "resume", slug, agent.name, execution, generation, RESUME_TEXT, launched, agent.pane_id
    )


def cleared(store: RedisStore, slug: str, agent: AgentRecord, calls: Any, homes: list[Path], now_ms: int) -> str:
    """End the process master ``agent`` left over on this host, if one still runs, for a resume order whose caller holds
    the launch lock: why it may not reopen its conversation, '' once it may."""
    from scripts.swarm import dead_resume, deliberate_exit

    if _carrying(agent.name):
        if holds(store, slug, agent, now_ms) or orphan(agent) is None:
            return KEPT
        if not ended(agent, calls, homes):
            return f"a process carrying {agent.name} still runs"
    over = store.config(slug).state in {"stopped", "stopping"} or deliberate_exit.recorded(store, slug, agent.name)
    return "" if not over and dead_resume.resumable(store, slug, agent, None) else "its conversation may not go on"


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
