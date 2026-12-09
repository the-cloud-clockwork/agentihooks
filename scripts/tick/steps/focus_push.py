"""The focus id push step of the tick: once per focus push period every live master and every live agent holding no
claimed task gets one information only inbox item, a fixed heading over the open focused, urgent and operator ordered
task ids."""

import json
from dataclasses import asdict
from typing import Any, cast

from scripts.swarm import focus_push
from scripts.swarm.execution import TERMINAL_STATES
from scripts.swarm.store import AgentRecord, SwarmConfig
from scripts.tick import registry
from scripts.tick.deadline import Deadline
from scripts.tick.ports.tools import Tools
from scripts.tick.step import Lane
from scripts.tick.steps import CallStep, hook_domains
from scripts.tick.steps.host import Get, held


def _focus_id_push(cli: Any, get: Get) -> list[str]:
    tools: Tools | None = get("tools")
    if tools is None:
        return []
    deadline: Deadline = get("deadline")
    off = tools.coordination.marked(focus_push.OFF, deadline=deadline)
    config = cast(SwarmConfig, tools.coordination.read(deadline=deadline))
    if config.focus_push_minutes == 0:
        tools.coordination.mark(focus_push.PENDING, None, deadline=deadline)
        return []
    slug: str = get("slug")
    now: int = cli.now_ms()
    kept = tools.coordination.marked(focus_push.PENDING, deadline=deadline)
    pending = _kept(kept, tools.coordination.marked(focus_push.KEPT_OFF, deadline=deadline), off)
    if pending and now - pending.at >= config.focus_push_minutes * focus_push.MINUTE_MS:
        tools.coordination.mark(focus_push.PENDING, None, deadline=deadline)
        pending = None
    if pending is None:
        last = tools.coordination.marked(focus_push.MARK, deadline=deadline)
        if not focus_push.due(last, config.focus_push_minutes, now) or not (found := focus_push.ids(get("doc"))):
            return []
        agents = tools.coordination.store_read("agents", (slug,), {}, deadline=deadline)
        pending = focus_push.PendingPush(now, found, [a.name for a in agents if a.state not in TERMINAL_STATES])
        if not _keep(tools, deadline, pending, off):
            return []
    tools.coordination.mark(focus_push.MARK, pending.at, deadline=deadline)
    agents = tools.coordination.store_read("agents", (slug,), {}, deadline=deadline)
    return _resume_focus_id_push(tools, deadline, agents, pending, off)


def _resume_focus_id_push(
    tools: Tools, deadline: Deadline, agents: list[AgentRecord], pending: focus_push.PendingPush, off: str | None
) -> list[str]:
    live = {agent.name: agent for agent in agents if agent.state not in TERMINAL_STATES}
    lines: list[str] = []
    for _ in range(len(pending.recipients)):
        deadline.live()
        name = pending.recipients.pop(0)
        if not _keep(tools, deadline, pending, off):
            return lines
        if name in live:
            lines.extend(focus_push.push(tools.inbox, deadline, [live[name]], pending.found, pending.at))
    return lines


def _keep(tools: Tools, deadline: Deadline, pending: focus_push.PendingPush, off: str | None) -> bool:
    """Keep ``pending`` as the swarm's focus push, with the off mark ``off`` read when the pass began kept beside it,
    while the push is still on and no set has turned it off since; otherwise drop the kept push and return False."""
    config = cast(SwarmConfig, tools.coordination.read(deadline=deadline))
    if config.focus_push_minutes == 0 or tools.coordination.marked(focus_push.OFF, deadline=deadline) != off:
        tools.coordination.mark(focus_push.PENDING, None, deadline=deadline)
        return False
    kept = json.dumps(asdict(pending)) if pending.recipients else None
    tools.coordination.mark(focus_push.KEPT_OFF, off, deadline=deadline)
    tools.coordination.mark(focus_push.PENDING, kept, deadline=deadline)
    return True


def _kept(kept: str | None, kept_off: str | None, off: str | None) -> focus_push.PendingPush | None:
    """The kept push ``kept`` when the off mark ``kept_off`` it was kept under is the off mark ``off``, else None."""
    if not kept or kept_off != off:
        return None
    return focus_push.PendingPush(**json.loads(kept))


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
