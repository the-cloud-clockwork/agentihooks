import time
from contextvars import copy_context
from threading import Event
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import patch

import pytest

from scripts.feature_checks.expert_seat_step_floor import check
from scripts.swarm import cli, timing
from scripts.swarm.store import RedisStore
from scripts.tick import engine, registry
from scripts.tick.deadline import Deadline
from scripts.tick.step import Context
from scripts.tick.steps import budgets
from tests.store_double import StoreDouble

pytestmark = pytest.mark.unit


def _store(walls: int, wall: float = 0.01) -> RedisStore:
    store = RedisStore(StoreDouble())
    for _ in range(walls):
        timing.append_step(
            store, "floor-probe", {"step": "expert seats", "budget_s": 1.0, "wall_s": wall, "phase": "finished"}
        )
    return store


@pytest.mark.parametrize("walls", [0, 60], ids=["empty", "fast-window"])
@pytest.mark.feature("expert-seat-step-floor")
def test_ten_seconds_of_store_reads_finish_successfully(walls: int) -> None:
    store = _store(walls)
    read_finished = Event()

    def store_read(_: Any, __: str) -> None:
        time.sleep(10.0)
        read_finished.set()

    def run() -> engine.StepRecord:
        budgets.resolve(store, "floor-probe")
        timing.SWARM.set(f"floor-probe-{walls}")
        step = next(step for step in registry.steps() if step.name == "expert seats")
        state = {"store": store, "slug": "floor-probe", "config": None, "runtime": None, "now_ms": 1, "box": {}}
        view = cast(Any, SimpleNamespace(read=lambda domain, key: state[key]))
        with (
            patch.object(cli.panic, "state", side_effect=store_read),
            patch.object(cli, "skip_refused", return_value=["seated"]),
        ):
            try:
                return engine.run_step(step, Context(view, Deadline.after(60.0)))
            finally:
                assert read_finished.wait(15.0)

    record = copy_context().run(run)
    assert record.outcome == engine.OK
    assert record.budget_s == 30.0
    assert record.result is not None
    assert record.result.writes[0].value == ["seated"]


@pytest.mark.feature("expert-seat-step-floor")
def test_live_p95_above_twenty_seconds_is_preserved() -> None:
    store = _store(60, 40.0)

    def run() -> None:
        budgets.resolve(store, "floor-probe")
        step = next(step for step in registry.steps() if step.name == "expert seats")
        assert budgets.budget_of(step.name) == step.budget_s == 60.0

    copy_context().run(run)


@pytest.mark.feature("expert-seat-step-floor")
def test_the_installed_check_accepts_the_floor_and_restores_the_live_context() -> None:
    before = budgets.LIVE.get()
    assert check()
    assert budgets.LIVE.get() is before


@pytest.mark.feature("expert-seat-step-floor")
def test_the_installed_check_refuses_the_old_floor(monkeypatch: pytest.MonkeyPatch) -> None:
    step = next(step for step in registry.steps() if step.name == "expert seats")
    monkeypatch.setattr(step, "floor_s", 2.0)
    monkeypatch.setitem(budgets.FLOORS, step.name, budgets.Timing(2.0, budgets.CRITICAL_S))
    assert not check()
