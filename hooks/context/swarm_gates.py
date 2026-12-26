"""The swarm session gates PreToolUse runs in order; the first that answers denies the call, and a gate that fails is
logged and passes."""

import sys
from typing import Any, cast

from hooks.common import log
from scripts.storage.errors import StoreError


def _recycle(tool_name: str, tool_input: dict, session_id: str) -> str | None:
    from hooks.context.context_recycle import gate

    return gate(tool_name, tool_input, session_id)


def _claim(tool_name: str, tool_input: dict, session_id: str) -> str | None:
    from hooks.context.claim_watch import check

    return check()


def _seat(tool_name: str, tool_input: Any, session_id: str) -> str | None:
    """Deny every tool call of a master that another one replaced while it was silent, launches included."""
    from scripts.gates.base import Who
    from scripts.swarm import hook_redis, seat_fence
    from scripts.swarm.naming import lane_of

    name: str = cast(Any, Who).from_env().name
    if lane_of(name) != seat_fence.MASTER:
        return None
    return seat_fence.refusal(hook_redis.client(), name) or None


def _lease(tool_name: str, tool_input: dict[str, Any], session_id: str) -> str | None:
    """Deny a duty of the front door to a front door, or its slave, whose hive no longer renews its lease."""
    from scripts.gates import entry, front_lease
    from scripts.gates.base import Call

    call = Call(tool=tool_name, tool_input=tool_input, session=session_id)
    return entry.refused(front_lease.GATE, call, front_lease.environ(session_id))


def lease_line(session_id: str) -> str:
    """What the operator's text to a front door that may not act now is told with, empty for every other session."""
    from scripts.gates import front_lease

    if sys.platform == "win32":
        return ""
    try:
        return front_lease.line(session_id)
    except (StoreError, OSError, RuntimeError, ValueError) as e:
        log("front door lease line failed", {"error": str(e)})
        return ""


GATES = (
    ("claim watch", _claim),
    ("seat fence", _seat),
    ("front door lease", _lease),
    ("context recycle gate", _recycle),
)


def pretool(tool_name: str, tool_input: dict, session_id: str) -> str | None:
    if sys.platform == "win32":
        return None
    for label, gate in GATES:
        try:
            block = gate(tool_name, tool_input, session_id)
        except (StoreError, OSError, RuntimeError, ValueError, SystemExit) as e:
            log(f"{label} failed", {"error": str(e)})
            continue
        if block:
            return block
    return None
