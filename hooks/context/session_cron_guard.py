"""Refuse a recurring schedule owned by a swarm agent's session before a native tool, the scheduler tool or the shell
creates it; seat crons, one shot wakes, sessions outside any swarm and the Session Root Cron of a quick swarm master
pass."""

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
QUICK_REFUSAL = (
    "A recurring schedule owned by this session is refused because it ends with the session. "
    'Aim it at your quick swarm seat on the durable scheduler: agentihooks cron add --expr "<cron>" --tz UTC '
    '--seat {seat} "<prompt>". One shot wakes stay open: agentihooks timer add, ScheduleWakeup or CronCreate with '
    "recurring false."
)
ROOT = "The one recurring session cron a quick swarm master sets is its {name}: {call}"
ALREADY = (
    "The {name} already runs in this session, and a quick swarm master runs one. CronList shows it; when it lists "
    "none, the list is recorded and the call passes."
)
SESSION = "--session"
SHORTEST = len("--ses")


def refusal(payload: dict[str, Any]) -> str | None:
    """Return the refusal for a tool call that would create a recurring schedule aimed at the session, else None."""
    fields: object = payload.get("tool_input")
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
    return _seated(payload.get("session_id"), fields if name == "croncreate" else None) if refused else None


def _seated(session_id: str | None, native: dict[str, object] | None = None) -> str | None:
    """The refusal for a session that holds a seat: launched by the swarm, a master seat taken by hand or a quick swarm
    seat, which is told its own address; None for every other session. The master of a quick swarm passes with one
    native session cron, its Session Root Cron word for word, once: a second one is refused while the file of session
    crons holds the first, and every other refusal names that call."""
    from hooks.context import session_crons
    from scripts.quick import member, root_cron
    from scripts.quick.layout import MASTER

    names = (os.environ.get("AGENTIHOOKS_AGENT_NAME"), str(master_coding.seat(session_id).get("name")))
    if any(parse(name) is not None for name in names):
        return REFUSAL
    quick = member.find(os.environ)
    if quick is None:
        return None
    told = QUICK_REFUSAL.format(seat=quick.address)
    if quick.seat.seat != MASTER:
        return told
    if native is not None and root_cron.named(native):
        if not session_crons.held(root_cron.named):
            return None
        return ALREADY.format(name=root_cron.NAME)
    return f"{told} {ROOT.format(name=root_cron.NAME, call=root_cron.CALL)}"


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
