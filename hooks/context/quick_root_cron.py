"""The Session Root Cron of a quick swarm master, enforced: the master is told to set it at its session start, with its
quick swarm block and at its stop while the file of session crons holds none, and each firing is followed by the
reminders added to it. A harness with no session cron is named and runs it as the durable cron of its seat. Only the
master of a quick swarm is told, never another session or a sub agent."""

import os
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

SET = (
    "{name} is not set in this session, and every quick swarm master runs it. Set it now, before anything else: {call}"
)
NO_SESSION_CRON = (
    "{name}: {harness} has no session cron, so this quick swarm master runs it as the durable cron of its seat. "
    "Set it now, before anything else: {durable}"
)


def told(found: Any, now: float | None = None) -> str:
    """What the holder of a quick swarm seat is told while it runs no Session Root Cron; empty for a master that runs
    it and for every seat but the master's."""
    from hooks.context import session_crons
    from hooks.targets import current_target
    from scripts.quick import root_cron
    from scripts.quick.layout import MASTER

    if found is None or found.seat.seat != MASTER:
        return ""
    at = time.time() if now is None else now
    harness = current_target()
    if harness in root_cron.SESSION_HARNESSES:
        held = session_crons.held(root_cron.named, at)
        return "" if held else SET.format(name=root_cron.NAME, call=root_cron.CALL)
    if root_cron.durable(found.folder, at):
        return ""
    return NO_SESSION_CRON.format(name=root_cron.NAME, harness=harness, durable=root_cron.DURABLE)


def missing(payload: Mapping[str, Any], environ: Mapping[str, str] | None = None, now: float | None = None) -> str:
    """What a quick swarm master is told while it runs no Session Root Cron; empty for a master that runs it, for a
    sub agent and for every other session."""
    from scripts.quick import member

    if payload.get("agent_id"):
        return ""
    return told(member.find(os.environ if environ is None else environ), now)


def stop(payload: Mapping[str, Any]) -> str:
    """The refusal of a quick swarm master's stop while it runs no Session Root Cron, once for each stop: the stop that
    follows the refusal passes, and so does one of a master whose handoff waits for its successor."""
    from scripts.quick import member, registry

    if payload.get("stop_hook_active"):
        return ""
    found = member.find(os.environ)
    if found is not None and found.seat.state == registry.PENDING:
        return ""
    return missing(payload)


def fired(payload: Mapping[str, Any], now: float | None = None) -> str:
    """The lines that follow a firing of the Session Root Cron at a quick swarm master: the reminders added to it;
    empty for any other prompt and any other session."""
    from scripts.quick import member, root_cron

    if not root_cron.fires(payload.get("prompt")):
        return ""
    folder = member.master_folder(os.environ)
    if not folder:
        return ""
    root_cron.keep_fired(Path(folder), time.time() if now is None else now)
    return root_cron.lines(Path(folder))
