"""The slave, master and dispatcher steps lose no launch result line: it leaves the store once the step returned it."""

import json
from contextlib import nullcontext
from importlib import import_module
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.storage.errors import StoreSilent
from scripts.swarm import seat_launch
from scripts.swarm.store import DISPATCH, MASTER, SLAVE, RedisStore, SwarmConfig
from scripts.tick import registry
from scripts.tick.deadline import Deadline
from tests.store_double import StoreDouble

SEAT_LAUNCH_SPAWN = True
SLUG = "sw"
FAILED = "the launch failed"
LATER = "a later launch failed"
STEPS = [("slave-seats", SLAVE), ("master scale", MASTER), ("dispatch seat", DISPATCH)]

pytestmark = [pytest.mark.unit, pytest.mark.parametrize(("name", "lane"), STEPS)]


@pytest.fixture
def store() -> RedisStore:
    swarm = RedisStore(StoreDouble())
    swarm.create(SwarmConfig(SLUG, "/repo", max_eng=2, max_ci=1))
    return swarm


def _add(store: RedisStore, lane: str, line: str) -> None:
    store.redis.rpush(seat_launch.results_key(store, SLUG, lane), json.dumps([line]))


def _pass(store: RedisStore, name: str, clock: list[float] | None = None) -> list[str]:
    """The lines one run of the registered step returns, none when it fails, with one second to its deadline."""
    now = clock or [0.0]
    import_module("scripts.tick.steps.masters")
    step: Any = {step.name: step for step in registry.steps()}[name]
    tick = SimpleNamespace(
        PLACING=nullcontext(),
        panic=SimpleNamespace(state=lambda store, slug: None),
        skip_refused=lambda call, *args: call(*args),
    )
    state: dict[str, Any] = {
        "slug": SLUG,
        "config": store.config(SLUG),
        "store": store,
        "runtime": SimpleNamespace(live_names=set, held=None),
        "doc": {"tasks": [], "phases": []},
        "now_ms": 5,
        "sleeping": False,
        "deadline": Deadline(1.0, lambda: now[0]),
        "box": {},
    }
    try:
        return step.call(tick, state.get)
    except StoreSilent:
        return []


def _during_work(monkeypatch: pytest.MonkeyPatch, happens: Any) -> None:
    """Have ``happens`` run once each step has read its lines and works on, when it asks which seats are reserved."""
    monkeypatch.setattr(seat_launch, "reserved", happens)


@pytest.mark.feature("seat-launch-lines-kept")
def test_a_step_that_fails_after_its_read_leaves_the_line_for_the_next_pass_which_reports_it_once(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch, name: str, lane: str
) -> None:
    _add(store, lane, FAILED)
    with monkeypatch.context() as failing:
        _during_work(failing, Mock(side_effect=StoreSilent("no answer")))
        assert _pass(store, name) == []
    assert [_pass(store, name), _pass(store, name)] == [[FAILED], []]


@pytest.mark.feature("seat-launch-lines-kept")
def test_a_step_that_returns_past_its_deadline_leaves_the_line_for_the_next_pass(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch, name: str, lane: str
) -> None:
    _add(store, lane, FAILED)
    clock = [0.0]

    def slow(*args: Any) -> set[str]:
        clock[0] = 2.0
        return set()

    with monkeypatch.context() as late:
        _during_work(late, slow)
        _pass(store, name, clock)
    assert clock == [2.0]
    assert [_pass(store, name), _pass(store, name)] == [[FAILED], []]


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
        _during_work(busy, adding)
        assert _pass(store, name) == [FAILED]
    assert [_pass(store, name), _pass(store, name)] == [[LATER], []]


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

    assert (_pass(store, name), asked()) == ([], [1, 0])
    _add(store, lane, FAILED)
    assert (_pass(store, name), asked()) == ([FAILED], [2, 1])
