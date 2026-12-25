"""Refuse a recurring schedule owned by a swarm agent's session before a native tool, the scheduler tool or the shell
creates it; seat crons, one shot wakes and sessions outside any swarm pass."""

import os
from pathlib import Path
from typing import Any, TypeGuard

from hooks.context import master_coding
from hooks.context.shell_commands import commands
from scripts.swarm.naming import parse  # pyright: ignore[reportUnknownVariableType]

REFUSAL = (
    "A recurring schedule owned by this session is refused because it ends with the session. "
    'Aim it at a seat on the durable scheduler: agentihooks cron add --expr "<cron>" --tz UTC --seat SEAT@SLUG '
    '"<prompt>". One shot wakes stay open: agentihooks timer add, ScheduleWakeup, CronCreate with recurring false, '
    "or agentihooks swarm SLUG wait."
)
SESSION = "--session"
SHORTEST = len("--ses")


def refusal(payload: dict[str, Any]) -> str | None:
    """Return the refusal for a tool call that would create a recurring schedule aimed at the session, else None."""
    fields: object = payload.get("tool_input")
    if not _seated(payload.get("session_id")):
        return None
    if not _mapping(fields):
        return None
    name = str(payload.get("tool_name")).split("__")[-1].lower()
    if name == "croncreate":
        refused = fields.get("recurring") is not False
    elif name == "cron_add":
        refused = fields.get("target") == "session"
    elif name == "bash":
        refused = _shell(fields.get("command") or fields.get("cmd"))
    else:
        return None
    return REFUSAL if refused else None


def _seated(session_id: str | None) -> bool:
    """Return True when the swarm launched this session under an agent name or it took a master seat by hand."""
    names = (os.environ.get("AGENTIHOOKS_AGENT_NAME"), str(master_coding.seat(session_id).get("name")))
    return any(parse(name) is not None for name in names)


def _mapping(value: object) -> TypeGuard[dict[str, object]]:
    """Return True when a tool input is a mapping of named fields."""
    return isinstance(value, dict)


def _shell(command: object) -> bool:
    """Return True when a shell command runs agentihooks cron add with a session target."""
    if not isinstance(command, str):
        return False
    try:
        found = commands(command)
    except ValueError:
        return False
    return any(_session_cron(tokens) for tokens in found)


def _session_cron(tokens: list[str]) -> bool:
    """Return True for one simple command that is agentihooks cron add with a session option."""
    if tokens[1:3] != ["cron", "add"] or Path(tokens[0]).name != "agentihooks":
        return False
    return any(_session_option(token) for token in tokens)


def _session_option(token: str) -> bool:
    """Return True for --session or an argparse prefix of it, with or without an attached value."""
    option = token.partition("=")[0]
    return len(option) >= SHORTEST and SESSION.startswith(option)
