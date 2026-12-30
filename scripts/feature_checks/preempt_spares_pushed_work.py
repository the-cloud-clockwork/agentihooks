"""Live check that the installed preemption leaves the seat of an agent with work pushed ten minutes ago, asks for it past
45 minutes or for an outage task, and asks nobody for a task no hive takes, over a store in memory."""

import os
from typing import Any, cast
from unittest.mock import patch

SLUG, LANE, NOW_MS, MINUTE_MS = "probe", "eng", 1_800_000_000_000, 60_000


def _asked(pushed_minutes: int, critical: bool = False, refusal: str = "") -> bool:
    """Whether the only holder, whose first push is that many minutes old, is told to hand off for an urgent task."""
    from scripts.hive import scope
    from scripts.inbox import bus, record_bell
    from scripts.inbox.store import InboxStore
    from scripts.swarm import fresh_proof, naming, preempt
    from scripts.swarm.store import AgentRecord, RedisStore

    lab = cast(Any, fresh_proof)
    store: Any = RedisStore(lab._lab_client(lab._LabRecords()))
    holder = AgentRecord(naming.build("engineer", "a1b2c3", 1), LANE, "held")
    waiting = {"id": "waiting", "rank": preempt.URGENT, "state": "open", "critical": critical}
    rows = {"held": {"id": "held", "state": "claimed"}, "waiting": waiting}
    doc = {"tasks": list(rows.values()), "phases": [], "freezes": []}
    placement = preempt.Placement(
        probe=lambda lane, task: refusal,
        pushed=lambda task, agent: NOW_MS - pushed_minutes * MINUTE_MS,
        safe=lambda holder: True,
    )
    with (
        patch.dict(os.environ, {preempt.PUSHED_MINUTES: ""}),
        patch.object(scope, "member", return_value=""),
        patch.object(bus, "publish"),
        patch.object(record_bell, "publish"),
    ):
        for at in (NOW_MS - 1, NOW_MS):
            cast(Any, preempt).step(SLUG, store, rows, doc, {LANE: ([waiting], [holder])}, at, placement)
        return bool(InboxStore(store.redis).open_items(holder.name))


def spared() -> bool:
    return [
        _asked(10),
        _asked(46),
        _asked(10, critical=True),
        _asked(46, refusal="no live hive takes it"),
    ] == [False, True, True, False]
