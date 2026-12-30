"""The tags of the served components: what each category declares, and which of them a session holds.

`role:<name>`, `master`, `ci` and `doctor` name an audience, and a session of any one of them is shown the component;
`swarm` and `connector:<name>` are each needed. The other tags only say what a component is and are shown to everyone.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from hooks.mcp._session import caller_value

ROLE = "role:"
SWARM = "swarm"
MASTER = "master"
CI = "ci"
DOCTOR = "doctor"
QUOTA = "quota"
OPERATOR = "operator"
DOCTRINE = "doctrine"
SKILL = "skill"
TEMPLATE = "template"
CONNECTOR = "connector:"
SAMPLING = "sampling"
DEPRECATED = "deprecated"
AUDIENCES = frozenset({MASTER, CI, DOCTOR})
HELD_BY_LANE = {"master": MASTER, "slave": MASTER, "ci": CI}
HELD_BY_ROLE = {"master": MASTER, "cicd": CI}
REPLACED_BY = "agentihooks/replaced-by"
KEEP_SHORT = {"anthropic/maxResultSizeChars": 8_000}


def _header_role() -> str:
    """The role in the profile header, a claim as every header is; its names are joined by a plus or a comma."""
    from hooks.mcp._library import role_in

    named = re.split(r"[+,]", caller_value("AGENTIHOOKS_PROFILE"))
    return role_in(name for name in named if re.fullmatch(r"[\w:-]+", name))


def _swarm_tags() -> list[str]:
    """What the swarm a session names gives it."""
    swarm = caller_value("AGENTIHOOKS_SWARM")
    if not swarm:
        return []
    from scripts.doctor.priming import SUFFIX

    return [SWARM, DOCTOR] if swarm.endswith(SUFFIX) else [SWARM]


async def session_tags() -> frozenset[str]:
    """The tags the calling session holds; its profile header names a role only where its home names none."""
    from hooks.mcp._library import UNREADABLE, caller_home

    try:
        home = await caller_home()
    except UNREADABLE:
        home = None
    role = (home.role if home else "") or _header_role()
    connectors = home.connectors if home else frozenset[str]()
    audiences = (HELD_BY_LANE.get(caller_value("AGENTIHOOKS_SWARM_LANE")), HELD_BY_ROLE.get(role))
    return frozenset(
        [
            *([ROLE + role] if role else []),
            *(audience for audience in audiences if audience),
            *(CONNECTOR + name for name in connectors),
            *_swarm_tags(),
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
