"""The slave, master, dispatcher and expert steps lose no launch result line: it leaves the store once the pass took it."""

import json
import threading
from contextlib import nullcontext
from importlib import import_module
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock

import pytest

from scripts.storage.errors import StoreSilent
from scripts.swarm import seat_launch
from scripts.swarm.expert_launch import LANE
from scripts.swarm.store import DISPATCH, MASTER, SLAVE, RedisStore, SwarmConfig
from scripts.tick import engine, registry
from scripts.tick.deadline import Deadline
from scripts.tick.step import Context, View
from scripts.tick.steps import actions, tasks
from tests.store_double import StoreDouble

SEAT_LAUNCH_SPAWN = True
SLUG = "sw"
FAILED = "the launch failed"
LATER = "a later launch failed"
WAIT_S = 10.0
STEPS = [("slave-seats", SLAVE), ("master scale", MASTER), ("dispatch seat", DISPATCH), ("expert seats", LANE)]

pytestmark = [pytest.mark.unit, pytest.mark.parametrize(("name", "lane"), STEPS)]


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> RedisStore:
    monkeypatch.setattr(import_module("scripts.swarm.tick"), "PLACING", nullcontext())
    swarm = RedisStore(StoreDouble())
    swarm.create(SwarmConfig(SLUG, "/repo", max_eng=2, max_ci=1))
    return swarm


def _add(store: RedisStore, lane: str, line: str) -> None:
    store.redis.rpush(seat_launch.results_key(store, SLUG, lane), json.dumps([line]))


def _step(name: str) -> Any:
    import_module("scripts.tick.steps.masters")
    return {step.name: step for step in registry.steps()}[name]


def _pass(store: RedisStore, name: str) -> tuple[engine.StepRecord, list[str]]:
    """One engine run of the registered step with the appliers of a pass: its record and the lines the pass took."""
    step = _step(name)
    state: dict[str, Any] = {
        "slug": SLUG,
        "config": store.config(SLUG),
        "store": store,
        "ledger": Mock(),
        "runtime": SimpleNamespace(live_names=set, held=None),
        "doc": {"tasks": [], "phases": []},
        "now_ms": 5,
        "sleeping": False,
        "box": {},
    }
    view = cast(View, SimpleNamespace(read=lambda domain, key: state.get(key)))
    context = Context(view, Deadline.after(60.0))
    (record,) = engine.run_group(step.group, context, [step], apply=tasks.appliers(state))
    return record, [line for line in actions([record]) if line in (FAILED, LATER)]


def _reported(store: RedisStore, name: str) -> list[list[str]]:
    return [_pass(store, name)[1] for _ in range(2)]


@pytest.mark.feature("seat-launch-lines-kept")
def test_a_step_that_fails_after_its_read_leaves_the_line_for_the_next_pass_which_reports_it_once(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch, name: str, lane: str
) -> None:
    _add(store, lane, FAILED)
    unanswered = Mock(side_effect=StoreSilent("no answer"))
    with monkeypatch.context() as failing:
        failing.setattr(seat_launch, "reserved", unanswered)
        assert _pass(store, name)[1] == []
    unanswered.assert_called()
    assert _reported(store, name) == [[FAILED], []]


@pytest.mark.feature("seat-launch-lines-kept")
def test_a_step_given_up_at_its_budget_leaves_the_line_for_the_next_pass(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch, name: str, lane: str
) -> None:
    _add(store, lane, FAILED)
    given_up, workers = threading.Event(), list[threading.Thread]()

    def slow(*args: Any) -> set[str]:
        workers.append(threading.current_thread())
        assert given_up.wait(WAIT_S)
        return set()

    with monkeypatch.context() as late:
        late.setattr(seat_launch, "reserved", slow)
        late.setattr(type(_step(name)), "budget_s", 0.3)
        record, taken = _pass(store, name)
        given_up.set()
        workers[0].join(WAIT_S)
    assert (record.lost, taken, workers[0].is_alive()) == (True, [], False)
    assert _reported(store, name) == [[FAILED], []]


@pytest.mark.feature("seat-launch-lines-kept")
def test_a_line_added_while_the_step_works_is_reported_by_the_next_pass(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch, name: str, lane: str
) -> None:
    _add(store, lane, FAILED)
    added: list[str] = []

    def adding(*args: Any) -> set[str]:
        if not added:
            added.append(LATER)
            _add(store, lane, LATER)
        return set()

    with monkeypatch.context() as busy:
        busy.setattr(seat_launch, "reserved", adding)
        assert _pass(store, name)[1] == [FAILED]
    assert _reported(store, name) == [[LATER], []]


@pytest.mark.feature("seat-launch-lines-kept")
def test_a_step_reads_its_lines_once_and_removes_them_once_even_when_the_removal_gets_no_answer(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch, name: str, lane: str
) -> None:
    lines = seat_launch.results_key(store, SLUG, lane)
    read, trim = Mock(wraps=store.redis.lrange), Mock(side_effect=StoreSilent("no answer"))
    monkeypatch.setattr(store.redis, "lrange", read)
    monkeypatch.setattr(store.redis, "ltrim", trim)

    def asked() -> list[int]:
        return [sum(call.args[0] == lines for call in seen.call_args_list) for seen in (read, trim)]

    assert (_pass(store, name)[1], asked()) == ([], [1, 0])
    _add(store, lane, FAILED)
    assert (_pass(store, name)[1], asked()) == ([FAILED], [2, 1])
