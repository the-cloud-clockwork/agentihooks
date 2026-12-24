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


GATES = (("claim watch", _claim), ("seat fence", _seat), ("context recycle gate", _recycle))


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
