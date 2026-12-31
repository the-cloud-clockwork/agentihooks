"""Live check that the installed tick engine rests a wide step for its whole interval since its last run ended and runs
it again once that has passed, asked of passes over a store held in memory."""

import time
from types import SimpleNamespace
from typing import cast
from unittest.mock import patch

SLUG = "probe"
WIDE, CRITICAL, FOLLOWER = "wide", "critical", "follower"
WIDE_S, CRITICAL_S = 120.0, 60.0
INSIDE = (61.0, 119.0)
PAST = 120.001


class Records:
    """The two store calls a step end is written and read with, over a dict."""

    def __init__(self) -> None:
        self.redis = self
        self.rows: dict[str, dict[str, str]] = {}

    def key(self, slug: str, name: str) -> str:
        return f"{slug}:{name}"

    def hset(self, key: str, field: str, value: str) -> None:
        self.rows.setdefault(key, {})[field] = value

    def hgetall(self, key: str) -> dict[str, str]:
        return dict(self.rows.get(key, {}))


def _outcomes(store: Records, start_s: float) -> dict[str, str]:
    """How each step of one recording pass that starts at ``start_s`` ended."""
    from scripts.feature_checks.tick_completed_before_record import Step
    from scripts.swarm import timing
    from scripts.tick import engine
    from scripts.tick.deadline import Deadline
    from scripts.tick.step import Context, Result, View

    steps = (
        Step(WIDE, lambda ctx: Result(), interval_s=WIDE_S),
        Step(CRITICAL, lambda ctx: Result(), interval_s=CRITICAL_S),
        Step(FOLLOWER, lambda ctx: Result(), needs=frozenset({WIDE})),
    )
    token = timing.PASS.set({"pass_id": SLUG, "start_ms": start_s * 1000, "failed_steps": []})
    try:
        with patch.object(timing, "append_record"), patch.object(timing, "append_step"), timing.tick(SLUG, store):
            records = engine.run_graph(steps, Context(cast(View, SimpleNamespace()), Deadline.after(10.0)))
    finally:
        timing.PASS.reset(token)
    return {record.name: record.outcome for record in records}


def rests() -> bool:
    """Whether the wide step runs, rests in each pass inside its interval, and runs in the first pass past it, while
    the critical step and the step that needs the wide one run in every pass."""
    from scripts.swarm import timing
    from scripts.tick import engine

    ran = {WIDE: engine.OK, CRITICAL: engine.OK, FOLLOWER: engine.OK}
    store = Records()
    if _outcomes(store, time.time()) != ran:
        return False
    ended = timing.step_ends(store, SLUG).get(WIDE)
    if ended is None:
        return False
    inside = [_outcomes(store, ended + after) for after in INSIDE]
    return (
        inside == [{**ran, WIDE: engine.SKIPPED}] * len(INSIDE)
        and timing.step_ends(store, SLUG)[WIDE] == ended
        and _outcomes(store, ended + PAST) == ran
    )
