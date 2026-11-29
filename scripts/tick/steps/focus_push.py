"""The focus id push step of the tick: once per focus push period every live agent gets one information only inbox
item holding only the open focused, urgent and operator ordered task ids."""

from typing import Any, cast

from scripts.swarm import focus_push
from scripts.swarm.store import SwarmConfig
from scripts.tick import registry
from scripts.tick.deadline import Deadline
from scripts.tick.ports.tools import Tools
from scripts.tick.step import Lane
from scripts.tick.steps import CallStep, hook_domains
from scripts.tick.steps.host import Get, held


def _focus_id_push(cli: Any, get: Get) -> list[str]:
    """Once the focus push period has passed since the push kept last and ids exist, keep this push's time first, so
    no pass sends the same period twice, then push the ids to every live agent; a pass run without ports pushes
    nothing. Return one action line per agent tried."""
    tools: Tools | None = get("tools")
    if tools is None:
        return []
    deadline: Deadline = get("deadline")
    config = cast(SwarmConfig, tools.coordination.read(deadline=deadline))
    slug: str = get("slug")
    now: int = cli.now_ms()
    last = tools.coordination.marked(focus_push.MARK, deadline=deadline)
    if not focus_push.due(last, config.focus_push_minutes, now) or not (found := focus_push.ids(get("doc"))):
        return []
    tools.coordination.mark(focus_push.MARK, now, deadline=deadline)
    agents = tools.coordination.store_read("agents", (slug,), {}, deadline=deadline)
    return focus_push.push(tools.inbox, deadline, agents, found, now)


registry.register(
    CallStep(
        "focus id push",
        "wrapper phases",
        held(_focus_id_push),
        needs=frozenset(),
        reads=hook_domains("doc"),
        writes=frozenset(),
        lane=Lane("slow"),
        effects=frozenset({"coordination", "inbox"}),
        feature="swarm-focus-id-push",
    )
)
