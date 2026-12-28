"""The tags of the served components: what each category declares, and which of them a session holds.

A component tagged `swarm`, `role:<name>` or `connector:<name>` is shown to the sessions that hold the tag. `operator`
marks what changes or shows the rules the operator sets and `deprecated` an old name; both are shown to everyone.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from hooks.mcp._session import caller_value

OPERATOR = "operator"
SWARM = "swarm"
DEPRECATED = "deprecated"
ROLE = "role:"
CONNECTOR = "connector:"
REPLACED_BY = "agentihooks/replaced-by"
WHOLE_TEXT = {"anthropic/maxResultSizeChars": 80_000}


def _header_role() -> str:
    """The role in the profile header, a claim as every header is; its names are joined by a plus or a comma."""
    from hooks.mcp._library import role_in

    named = re.split(r"[+,]", caller_value("AGENTIHOOKS_PROFILE"))
    return role_in(name for name in named if re.fullmatch(r"[\w:-]+", name))


async def session_tags() -> frozenset[str]:
    """The tags the calling session holds; its profile header names a role only where its home names none."""
    from hooks.mcp._library import UNREADABLE, caller_home

    try:
        home = await caller_home()
    except UNREADABLE:
        home = None
    role = (home.role if home else "") or _header_role()
    connectors = home.connectors if home else frozenset[str]()
    return frozenset(
        [
            *([ROLE + role] if role else []),
            *(CONNECTOR + name for name in connectors),
            *([SWARM] if caller_value("AGENTIHOOKS_SWARM") else []),
        ]
    )


def replaced_by(new: str) -> dict[str, str]:
    return {REPLACED_BY: new}


def deprecated_alias(
    mcp: Any, old: str, new: str, answer: Callable[..., str] | None = None, *, reads: bool = False
) -> None:
    """Serve an old tool name beside the new one, tagged deprecated and naming its replacement.

    The old name is the new tool itself; one that took other arguments passes the function that still answers it.
    """
    from hooks.mcp._tools import tool

    if answer is not None:
        tool(mcp, reads=reads, name=old, meta=replaced_by(new), tags={DEPRECATED})(answer)
        return
    from scripts.mcp_serving.visibility import OldName

    mcp.add_transform(OldName(old, new))
