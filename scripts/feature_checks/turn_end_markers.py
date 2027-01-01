"""Live check that the end of a turn, of a session and of a helper, writes its markers only through the brain connector
and not at all while the writer or the connector is off. Every other step of the turn end is left out, and nothing is
sent."""

import os
from collections.abc import Callable
from contextlib import ExitStack
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock, patch

from scripts.swarm import naming

WORDS = "the last words of a made up turn"
LEFT_OUT = (
    "_stop_block_for",
    "master_checkpoints",
    "_confirm_inbox",
    "_link_codex_rollout",
    "_swarm_heartbeat",
    "_master_login_checkpoint",
    "otel",
    "log",
)


class _Handed(Exception):
    """The step after the connectors was reached."""


def through_connector() -> bool:
    """Whether a session and a helper write once with the connector, and never without it or with the writer off."""
    once = [(speaker, "", WORDS) for speaker in _speakers()]
    return _written("brain", True) == once and _written("off", True) == [] and _written("brain", False) == []


def _speakers() -> tuple[str, str]:
    first, second = (naming.build("engineer", "a1b2c3", number) for number in (1, 2))
    return first, second


def _written(connectors: str, writer: bool) -> list[tuple[str, str, str]]:
    """The session, transcript and last words of each write after one turn of a session and one of its helper."""
    from hooks import _async, config, hook_manager
    from hooks.connectors import discovery
    from hooks.context import (
        brain_writer_hook,
        branch_guard,
        broadcast,
        doctrine_triggers,
        enforcement,
        prod_lockdown,
    )
    from hooks.lifecycle import helpers

    session, helper = _speakers()
    written: list[tuple[str, str, str]] = []

    def write(speaker: str, transcript: str, last_message: str = "") -> None:
        written.append((speaker, transcript, last_message))

    def at_once(job: Callable[..., Any], *args: Any, timeout_sec: int, task_name: str, **named: Any) -> None:
        job(*args, **named)

    with ExitStack() as stack:
        stack.enter_context(patch.dict(os.environ, {"AGENTIHOOKS_CONNECTORS": connectors}))
        stack.enter_context(patch.multiple(hook_manager, **{name: Mock(return_value=None) for name in LEFT_OUT}))
        for target, name, value in (
            (config, "BRAIN_WRITER_ENABLED", writer),
            (discovery, "load", Mock(return_value=SimpleNamespace())),
            (doctrine_triggers, "session_home", Mock(return_value=None)),
            (_async, "fork_and_call", at_once),
            (brain_writer_hook, "write_markers", write),
            (hook_manager, "_request_trace_flush", Mock(side_effect=_Handed)),
            (helpers, "end", Mock()),
            (enforcement, "forget_sub_agent", Mock()),
            (broadcast, "end_sub_agent", Mock()),
            (branch_guard, "clear_branch_signal", Mock()),
            (branch_guard, "clear_pr_signal", Mock()),
            (prod_lockdown, "clear_bypass", Mock()),
            (prod_lockdown, "clear_release_signal", Mock()),
        ):
            stack.enter_context(patch.object(target, name, value))
        try:
            cast(Any, hook_manager).on_stop({"session_id": session, "last_assistant_message": WORDS})
        except _Handed:
            hook_manager.on_subagent_stop({"agent_id": helper, "last_assistant_message": WORDS})
    return written
