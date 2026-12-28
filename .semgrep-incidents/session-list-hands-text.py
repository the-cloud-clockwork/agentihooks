from typing import Any

# ruleid: session-list-hands-text
from hooks.common import inject_context

# ruleid: session-list-hands-text
from hooks.common import inject_context as tell

# ruleid: session-list-hands-text
from hooks.common import inject_context, log

# ruleid: session-list-hands-text
from hooks.targets.emitter import buffer_context

# ok: session-list-hands-text
from hooks.common import log

from hooks import common
from hooks.targets import emitter


def check_and_inject_broadcasts(session_id: str, pending: list[dict[str, Any]]) -> None:
    for message in pending:
        # ruleid: session-list-hands-text
        inject_context(message["message"], kind="alert")
        # ruleid: session-list-hands-text
        common.inject_context(message["message"])
        # ruleid: session-list-hands-text
        buffer_context(message["message"])
        # ruleid: session-list-hands-text
        emitter.buffer_context(message["message"], "brain")


def register_session(session_id: str, sessions: dict[str, dict[str, Any]]) -> None:
    # ok: session-list-hands-text
    sessions[session_id] = {"status": "alive"}
    # ok: session-list-hands-text
    log("session registered", {"session_id": session_id})
