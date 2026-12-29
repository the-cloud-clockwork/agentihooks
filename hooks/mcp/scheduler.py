"""Scheduler MCP tools — timers, stopwatches and crons that deliver a message to a target.

A target is fleet (a broadcast), swarm (one inbox item per live agent of the swarm named by name),
seat (the seat address in name) or session (the session name in name). Ids come from the scheduler.
"""

import json
import os
from collections.abc import Callable
from typing import Any

import anyio.to_thread

from hooks.common import log
from hooks.mcp._session import caller_environ, env_fallback_allowed, resolve_session_id
from scripts.scheduler import commands


def owner(session_id: str, agent_name: str) -> str:
    if agent_name:
        return agent_name
    if not env_fallback_allowed():
        caller = caller_environ().get("AGENTIHOOKS_AGENT_NAME") or resolve_session_id(session_id)
        if not caller:
            raise commands.CommandError(
                "pass agent_name or session_id: this server cannot tell which session is calling"
            )
        return caller
    from scripts.inbox.cli import identity

    return identity({**os.environ, "CLAUDE_CODE_SESSION_ID": session_id} if session_id else None)


def answer(tool: str, action: Callable[[], dict[str, Any]]) -> str:
    try:
        return json.dumps({"success": True, **action()})
    except Exception as e:
        log(f"MCP {tool} failed", {"error": str(e)})
        return json.dumps({"success": False, "error": str(e)})


def _listed(kind: str) -> dict:
    found = commands.listed(commands.connect(), kind)
    return {"entries": found, "count": len(found)}


async def timer_add(
    message: str,
    delay: str = "",
    at: str = "",
    target: str = "fleet",
    name: str = "",
    session_id: str = "",
    agent_name: str = "",
) -> str:
    """Fire message once at a target, after delay or at a time.

    Args:
        message: Text delivered when the timer fires.
        delay: Seconds, or a number with s, m, h or d (90, 5m, 2h). Give delay or at.
        at: ISO time such as 2026-10-18T09:30:00+00:00. Give delay or at.
        target: fleet, swarm, seat or session.
        name: Swarm slug, seat address or session name; empty for fleet.
        session_id: The calling session; required when the server serves many sessions and agent_name is empty.
        agent_name: The calling swarm agent's name; owns the schedule, and a swarm firing skips it.

    Returns:
        JSON with the timer entry and its id.
    """

    def action() -> str:
        def action() -> dict[str, Any]:
            if bool(delay) == bool(at):
                raise commands.CommandError("give delay or at")
            when = {"at": commands.moment(at)} if at else {"delay": commands.seconds(delay)}
            slot = commands.target_slot(target, name)
            on = commands.seat_home(commands.connect(), slot)
            return {"entry": commands.add_timer(on, owner(session_id, agent_name), slot, message, **when)}

        return answer("timer_add", action)

    return await anyio.to_thread.run_sync(action)


async def timer_list() -> str:
    """List timers still waiting to fire on this machine, soonest first. Those aimed at a swarm's seats are included,
    whichever machine made them."""

    def action() -> str:
        return answer("timer_list", lambda: _listed("timer"))

    return await anyio.to_thread.run_sync(action)


async def timer_cancel(timer_id: str) -> str:
    """Cancel a timer that has not fired."""

    def action() -> str:
        return answer("timer_cancel", lambda: {"entry": commands.withdraw(commands.connect(), "timer", timer_id)})

    return await anyio.to_thread.run_sync(action)


async def stopwatch_start(
    message: str, limit: str, target: str = "fleet", name: str = "", session_id: str = "", agent_name: str = ""
) -> str:
    """Start a stopwatch that delivers message to a target when its elapsed time crosses limit.

    Args:
        message: Text delivered when the limit is reached.
        limit: Seconds, or a number with s, m, h or d.
        target: fleet, swarm, seat or session.
        name: Swarm slug, seat address or session name; empty for fleet.
        session_id: The calling session; required when the server serves many sessions and agent_name is empty.
        agent_name: The calling swarm agent's name; owns the schedule, and a swarm firing skips it.

    Returns:
        JSON with the stopwatch entry and its id.
    """

    def action() -> str:
        def action() -> dict[str, Any]:
            slot = commands.target_slot(target, name)
            entry = commands.start_stopwatch(
                commands.connect(), owner(session_id, agent_name), slot, message, limit=commands.seconds(limit)
            )
            return {"entry": entry}

        return answer("stopwatch_start", action)

    return await anyio.to_thread.run_sync(action)


async def stopwatch_stop(stopwatch_id: str) -> str:
    """Stop a running stopwatch and report its elapsed seconds."""

    def action() -> str:
        return answer("stopwatch_stop", lambda: {"entry": commands.stop_stopwatch(commands.connect(), stopwatch_id)})

    return await anyio.to_thread.run_sync(action)


async def stopwatch_show(stopwatch_id: str) -> str:
    """Show a stopwatch with its state and elapsed seconds."""

    def action() -> str:
        return answer("stopwatch_show", lambda: {"entry": commands.show_stopwatch(commands.connect(), stopwatch_id)})

    return await anyio.to_thread.run_sync(action)


async def cron_add(
    message: str,
    expression: str,
    target: str = "fleet",
    name: str = "",
    timezone: str = "UTC",
    session_id: str = "",
    agent_name: str = "",
) -> str:
    """Deliver message to a target on every match of a five field cron expression.

    Args:
        message: Text delivered on each firing.
        expression: Five fields: minute hour day month weekday.
        target: fleet, swarm, seat or session.
        name: Swarm slug, seat address or session name; empty for fleet.
        timezone: Time zone the expression is read in.
        session_id: The calling session; required when the server serves many sessions and agent_name is empty.
        agent_name: The calling swarm agent's name; owns the schedule, and a swarm firing skips it.

    Returns:
        JSON with the cron entry and its id.
    """

    def action() -> str:
        def action() -> dict[str, Any]:
            slot = commands.target_slot(target, name)
            on = commands.seat_home(commands.connect(), slot)
            entry = commands.add_cron(
                on, owner(session_id, agent_name), slot, message, expression=expression, timezone=timezone
            )
            return {"entry": entry}

        return answer("cron_add", action)

    return await anyio.to_thread.run_sync(action)


async def cron_list() -> str:
    """List cron schedules on this machine, next firing first. Those aimed at a swarm's seats are included, whichever
    machine made them."""

    def action() -> str:
        return answer("cron_list", lambda: _listed("cron"))

    return await anyio.to_thread.run_sync(action)


async def cron_remove(cron_id: str) -> str:
    """Remove a cron schedule."""

    def action() -> str:
        return answer("cron_remove", lambda: {"entry": commands.withdraw(commands.connect(), "cron", cron_id)})

    return await anyio.to_thread.run_sync(action)


TOOLS = (
    timer_add,
    timer_list,
    timer_cancel,
    stopwatch_start,
    stopwatch_stop,
    stopwatch_show,
    cron_add,
    cron_list,
    cron_remove,
)
READERS = (
    timer_list,
    stopwatch_show,
    cron_list,
)


def register(mcp: Any) -> None:
    from mcp.types import ToolAnnotations

    for function in TOOLS:
        mcp.tool(
            function,
            output_schema=None,
            tags=None,
            annotations=ToolAnnotations(read_only_hint=function in READERS),
            meta=None,
        )
