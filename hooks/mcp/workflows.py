"""Workflows MCP category: the loaded workflows, runs on a case, their saved state, and schedules that start them."""

import json
from collections.abc import Callable
from dataclasses import replace
from functools import partial
from importlib import import_module
from pathlib import Path
from types import ModuleType
from typing import Any

import anyio.to_thread

from hooks.mcp._session import caller_environ, caller_folder, caller_path

NESTED = "workflow_run is refused inside a worker run, so runs cannot nest"
KINDS = ("timer", "cron")


def _module(name: str) -> Any:
    """A module imported on first use, so listing the tools never loads it."""
    return import_module(name)


def _respond(call: Callable[[], Any]) -> str:
    """The call's result as JSON, or a refusal carrying its error."""
    try:
        return json.dumps(call())
    except (OSError, ValueError) as exc:
        return json.dumps({"success": False, "error": str(exc)})


def listed() -> dict[str, Any]:
    """Every workflow the current folder resolves, with its layer and file, and the load errors."""
    found, errors = _module("scripts.workflows.loader").resolve(Path(caller_folder()))
    workflows = [{"name": name, "layer": found[name].layer, "path": str(found[name].path)} for name in sorted(found)]
    return {"success": True, "workflows": workflows, "errors": errors}


def definition(name: str) -> Any:
    """The named workflow as the current folder resolves it."""
    found, _ = _module("scripts.workflows.loader").resolve(Path(caller_folder()))
    if name not in found:
        raise ValueError(f"no workflow named {name}")
    return found[name].workflow


def start(name: str, case: str, wait: bool) -> Any:
    """Run the named workflow on the case to its end, or hand it to a detached resume."""
    if _module("hooks.context.worker_mode").active(caller_environ()):
        raise ValueError(NESTED)
    return _module("hooks.mcp.agents").launch(definition(name), case, wait)


def scheduled(name: str, case: str, moment: dict[str, str], timezone: str, owner: Callable[[], str]) -> dict[str, Any]:
    """Arm a cron or timer whose target starts the named workflow on the case file."""
    commands = _module("scripts.scheduler.commands")
    if sum(1 for value in moment.values() if value) != 1:
        raise commands.CommandError("give one of expression or when")
    definition(name)
    slot = replace(commands.target_slot("workflow", name, caller_path(case)), project=caller_folder())
    scheduler = commands.connect()
    message = f"workflow {name}"
    if moment["expression"]:
        entry = commands.add_cron(scheduler, owner(), slot, message, expression=moment["expression"], timezone=timezone)
    else:
        entry = commands.add_timer(scheduler, owner(), slot, message, **_when(commands, moment["when"]))
    return {"entry": entry}


def _when(commands: ModuleType, text: str) -> dict[str, float]:
    """A duration such as 5m as a delay, else an ISO time with an offset as a moment."""
    try:
        return {"delay": commands.seconds(text)}
    except commands.CommandError:
        return {"at": commands.moment(text)}


def unscheduled(schedule_id: str) -> dict[str, Any]:
    """Cancel an open cron or timer whose target is a workflow."""
    commands = _module("scripts.scheduler.commands")
    scheduler = commands.connect()
    refusal = commands.CommandError(f"no workflow schedule {schedule_id}")
    try:
        record = scheduler.get(schedule_id).record
    except KeyError:
        raise refusal from None
    if record["kind"] not in KINDS or not any(slot["kind"] == "workflow" for slot in record["slots"]):
        raise refusal
    return {"entry": commands.cancel(scheduler, record["kind"], schedule_id)}


async def workflow_list() -> str:
    """Every workflow loaded from the package, bundle, profile and project layers, with its layer and file."""

    def action() -> str:
        return _respond(listed)

    return await anyio.to_thread.run_sync(action)


async def workflow_run(name: str, case: str, wait: bool = True) -> str:
    """Run one workflow on a case; refused inside a worker run.

    Args:
        name: the workflow name, as workflow_list shows it.
        case: the case text the workflow works on.
        wait: true returns the finished run; false returns the running state at once,
            read later with workflow_status and its run id.
    """

    def action() -> str:
        return _respond(lambda: start(name, case, wait))

    return await anyio.to_thread.run_sync(action)


async def workflow_status(run: str) -> str:
    """The saved state of a workflow run.

    Args:
        run: the run id, as workflow_run returns it.
    """

    def action() -> str:
        return _respond(
            lambda: _module("scripts.workflows.store").load(_module("scripts.workflows.cli").run_folder(run))
        )

    return await anyio.to_thread.run_sync(action)


async def workflow_schedule(
    name: str,
    case: str,
    expression: str = "",
    when: str = "",
    timezone: str = "UTC",
    session_id: str = "",
    agent_name: str = "",
) -> str:
    """Start a workflow on a case file on every match of a cron expression, or once at a delay or time.

    Args:
        name: the workflow name, as workflow_list shows it.
        case: path to the case file the run reads when it fires.
        expression: five cron fields: minute hour day month weekday. Give one of expression or when.
        when: one firing, after a duration (90, 5m, 2h) or at an ISO time such as 2026-10-18T09:30:00+00:00.
        timezone: time zone the expression is read in.
        session_id: the calling session; required when the server serves many sessions and agent_name is empty.
        agent_name: the calling swarm agent's name; owns the schedule.

    Returns:
        JSON with the schedule entry and its id.
    """

    def action() -> str:
        tools = _module("hooks.mcp.scheduler")
        moment = {"expression": expression, "when": when}
        caller = partial(tools.owner, session_id, agent_name)
        return tools.answer("workflow_schedule", lambda: scheduled(name, case, moment, timezone, caller))

    return await anyio.to_thread.run_sync(action)


async def workflow_unschedule(schedule_id: str) -> str:
    """Cancel a workflow schedule that has not ended.

    Args:
        schedule_id: the id workflow_schedule returned.
    """

    def action() -> str:
        return _module("hooks.mcp.scheduler").answer("workflow_unschedule", lambda: unscheduled(schedule_id))

    return await anyio.to_thread.run_sync(action)


TOOLS = (
    workflow_list,
    workflow_run,
    workflow_status,
    workflow_schedule,
    workflow_unschedule,
)
READERS = (workflow_list, workflow_status)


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
