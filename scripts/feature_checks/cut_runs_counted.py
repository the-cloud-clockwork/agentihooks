"""Live check that the installed step starvation alarm counts a cut run that ended with success, asked of the registered
step on records held in memory: the exits sweep of 28 December 2026, cut at its lane end in four passes in a row."""

import json
import os
from importlib import import_module
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import patch

SLUG = "probe"
STEP = "exits sweep"
BEGAN = 1_798_434_300_000
PASSES = (
    (1_798_434_437_708, 1_798_434_457_056, 1_798_434_463_980),
    (1_798_434_585_120, 1_798_434_594_780, 1_798_434_603_590),
    (1_798_434_699_537, 1_798_434_705_121, 1_798_434_711_370),
    (1_798_434_820_195, 1_798_434_833_741, 1_798_434_834_440),
)


def _alarms(outcome: str) -> list[int]:
    """The alarms each read sent when every cut run ended with ``outcome``. A pass names when its cut row was stored,
    when the run's own row was stored and when the alarm step read."""
    from scripts.inbox.record_client import GATE, ON_RECORDS, StoreClient
    from scripts.swarm import cli, fresh_proof
    from scripts.swarm.health import step_starvation
    from scripts.swarm.store import RedisStore
    from scripts.tick import engine, registry

    import_module("scripts.tick.steps.report")
    records = cast(Any, fresh_proof)._LabRecords()
    records.put(GATE, ON_RECORDS.encode())
    store: Any = cast(Any, RedisStore)(StoreClient(lambda: records))
    step = cast(Any, next(step for step in registry.steps() if step.name == "step starvation"))
    pass_state: dict[str, Any] = {"store": store, "slug": SLUG, "box": {}}

    def read(at: int) -> int:
        with patch.object(cli, "now_ms", return_value=at):
            sent = step.call(SimpleNamespace(), pass_state.__getitem__)
        if raised := pass_state["box"].get("raised"):
            raise raised
        return len(sent)

    def stored(stream: str, at: int, row: dict[str, Any]) -> None:
        store.redis.xadd(store.key(SLUG, stream), {"record": json.dumps({"step": STEP, **row})}, id=f"{at}-0")

    with patch.dict(os.environ, {engine.CADENCE_ENV: "2"}), patch.object(step_starvation, "InboxStore"):
        sent = [read(BEGAN)]
        for number, (cut_at, ended_at, read_at) in enumerate(PASSES):
            stored("tick:records", cut_at, {"pass_id": f"p{number}", "outcome": engine.CUT, "cut": True})
            stored("tick:steps", ended_at, {"pass_id": f"p{number}", "outcome": outcome, "budget_s": 134.0})
            sent.append(read(read_at))
    return sent


def counted() -> bool:
    """Whether cut runs that ended with success send no alarm, and cut runs that were abandoned send one."""
    return _alarms("success") == [0, 0, 0, 0, 0] and _alarms("abandoned") == [0, 0, 0, 0, 1]
