"""The master loop step of the tick: once per twenty minute window the master seat gets one inbox item holding its
computed duties, marked sent only once the inbox store holds that window's item."""

import json
from functools import partial
from typing import Any

from scripts.swarm import master_loop
from scripts.tick import registry
from scripts.tick.deadline import Deadline
from scripts.tick.ports.tools import Tools
from scripts.tick.step import Lane
from scripts.tick.steps import CallStep, hook_domains, pass_domains
from scripts.tick.steps.host import Get, held, resumed, viewed


def _hget(tools: Tools, deadline: Deadline, name: str, key: str) -> Any:
    return tools.coordination.store_read("redis.hget", (name, key), {}, deadline=deadline)


def _get(tools: Tools, deadline: Deadline, name: str) -> Any:
    return tools.coordination.store_read("redis.get", (name,), {}, deadline=deadline)


def _master_loop(cli: Any, get: Get) -> list[str]:
    """Send the master seat this window's duties when the window is due, from the pass ledger, pull view, agents and
    the live agents step's live set, and mark the window sent once the store holds its item."""
    tools: Tools | None = get("tools")
    if tools is None:
        return []
    deadline: Deadline = get("deadline")
    slug: str = get("slug")
    now: int = cli.now_ms()
    last = tools.coordination.marked(master_loop.MARK, deadline=deadline)
    if not master_loop.due(last, now):
        return []
    snap = master_loop.Snapshot(
        get("doc"),
        getattr(get("view"), "snapshots", {}),
        get("agents"),
        frozenset(get("box")["live"]),
        partial(_hget, tools, deadline),
        now,
        partial(_get, tools, deadline),
    )
    found = master_loop.digest(snap)
    before = master_loop.remembered(tools.coordination.marked(master_loop.TOLD, deadline=deadline))
    body = master_loop.text(slug, found, before)
    sent = master_loop.deliver(tools.inbox, deadline, slug, last, body)
    if sent.accepted and sent.text == body:
        tools.coordination.mark(master_loop.TOLD, json.dumps(sorted(master_loop.told(found))), deadline=deadline)
    if sent.accepted:
        tools.coordination.mark(master_loop.MARK, now, deadline=deadline)
    return [sent.line]


registry.register(
    CallStep(
        "master loop",
        "wrapper events",
        held(resumed("master loop", viewed("master loop", _master_loop))),
        needs=frozenset({"tick view", "live agents"}),
        reads=pass_domains("agents", "live", "view") | hook_domains("doc"),
        writes=frozenset(),
        lane=Lane("tick"),
        effects=frozenset({"coordination", "inbox"}),
        feature="master-loop-seat-inbox",
    )
)
