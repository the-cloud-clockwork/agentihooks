"""A placing step given up at its budget lets go of the host placement lock and stores nothing after that."""

import time
from collections.abc import Callable, Iterator
from contextvars import copy_context
from dataclasses import dataclass
from pathlib import Path
from threading import Event, Thread
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.swarm import controller, ledger_client, seat_spawn, tenure
from scripts.swarm.store import RedisStore, SwarmConfig
from scripts.swarm.tick import Placed
from scripts.tick import engine, pool
from scripts.tick.deadline import Deadline
from scripts.tick.step import Context, Domain, Lane, Result
from tests.store_double import StoreDouble

pytestmark = pytest.mark.unit

SLUG = "sw"
GIVEN_UP = "given up"
SHORT_S = 1.0
LONG_S = 5.0
WAIT_S = 30.0


def now_ms() -> int:
    return int(time.time() * 1000)


class View:
    def read(self, domain: Domain, key: str) -> object | None:
        return None


@dataclass
class Step:
    name: str
    action: Callable[[], object]
    budget_s: float
    needs: frozenset[str] = frozenset()
    lane: Lane = Lane("critical")
    group: str = "placement"
    interval_s: float = 0.0
    reads: frozenset[Domain] = frozenset()
    writes: frozenset[Domain] = frozenset()
    effects: frozenset[str] = frozenset()
    feature: str = ""

    def run(self, ctx: Context) -> Result:
        self.action()
        return Result()


def run(name: str, action: Callable[[], object], budget_s: float) -> engine.StepRecord:
    return engine.run_step(Step(name, action, budget_s), Context(View(), Deadline.after(WAIT_S)))


class Rig:
    """One host placement lock, one store, and the moment the step that was given up gets its answer."""

    def __init__(self, path: Path) -> None:
        self.lock, self.store, self.answer = pool.HostLock(path), StoreDouble(), Event()

    def placing(self, name: str, work: Callable[[], object], budget_s: float = LONG_S) -> engine.StepRecord:
        def locked() -> None:
            with self.lock:
                work()

        return run(name, locked, budget_s)

    def late(self, work: Callable[[], object]) -> engine.StepRecord:
        """Give up a placing step that waits for its answer and goes on with work once it has it."""

        def waits() -> None:
            self.answer.wait(WAIT_S)
            work()

        return self.placing(GIVEN_UP, waits, SHORT_S)

    def finish(self) -> None:
        """Give the step that was given up its answer and wait for its thread to end."""
        self.answer.set()
        if (worker := engine._RUNNING.get((None, GIVEN_UP))) is not None:
            worker.join(WAIT_S)
            assert not worker.is_alive()


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[Rig]:
    found = Rig(tmp_path / "placing.lock")
    yield found
    found.finish()


@pytest.mark.feature("given-up-step-frees-placement-lock")
def test_the_next_placing_step_runs_once_a_slow_store_has_one_given_up(rig: Rig) -> None:
    def slow(*command: Any) -> None:
        if command[:2] == ("GET", "agents"):
            rig.answer.wait(WAIT_S)

    def first() -> None:
        rig.store.get("agents")
        rig.store.set("seat", "first")

    rig.store.server.on_command = slow
    one = rig.placing(GIVEN_UP, first, SHORT_S)
    two = rig.placing("next", lambda: rig.store.set("seat", "second"))
    assert (one.outcome, two.outcome) == (engine.LATE, engine.OK)
    rig.finish()
    assert rig.store.get("seat") == "second"


@pytest.mark.feature("given-up-step-frees-placement-lock")
def test_a_write_on_its_way_ends_before_the_next_placing_step_starts(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    records = rig.store.server.records()
    send, sending, started = records._send, Event(), Event()
    seen: list[str | None] = []

    def slow(messages: Any, name: str) -> int | None:
        if not sending.is_set():
            sending.set()
            rig.answer.wait(WAIT_S)
        return send(messages, name)

    def second() -> None:
        started.set()
        seen.append(rig.store.get("seat"))

    monkeypatch.setattr(records, "_send", slow)
    assert rig.placing(GIVEN_UP, lambda: rig.store.set("seat", "first"), SHORT_S).abandoned
    assert sending.is_set()
    follower = Thread(target=rig.placing, args=("next", second))
    follower.start()
    try:
        assert not started.wait(SHORT_S), "two steps placed at once"
    finally:
        rig.finish()
        follower.join(WAIT_S)
    assert seen == ["first"]


@pytest.mark.feature("given-up-step-frees-placement-lock")
def test_a_write_of_a_thread_keeps_the_lock_after_the_given_up_step_left_it(rig: Rig) -> None:
    writing, written, left = Event(), Event(), Event()

    def write() -> None:
        with tenure.write():
            writing.set()
            written.wait(WAIT_S)

    def work() -> None:
        with rig.lock:
            thread.append(Thread(target=copy_context().run, args=(write,)))
            thread[0].start()
            rig.answer.wait(WAIT_S)
        left.set()

    thread: list[Thread] = []
    assert run(GIVEN_UP, work, SHORT_S).abandoned
    assert writing.is_set()
    rig.finish()
    assert left.is_set()
    assert rig.lock.locked()
    written.set()
    thread[0].join(WAIT_S)
    assert not rig.lock.locked()


@pytest.mark.feature("given-up-step-frees-placement-lock")
def test_a_step_given_up_while_it_waits_for_the_lock_places_nothing_once_it_has_it(rig: Rig) -> None:
    with rig.lock:
        assert rig.placing(GIVEN_UP, lambda: rig.store.set("seat", "late"), SHORT_S).abandoned
    rig.finish()
    assert rig.store.get("seat") is None
    assert not rig.lock.locked()


@pytest.mark.feature("given-up-step-frees-placement-lock")
def test_a_step_that_ends_in_its_budget_keeps_the_lock_to_its_end(rig: Rig) -> None:
    held: list[bool] = []

    def work() -> None:
        rig.store.set("seat", "one")
        held.append(rig.lock.locked())
        rig.store.set("seat", "two")
        held.append(rig.lock.locked())

    assert rig.placing("next", work).outcome == engine.OK
    assert held == [True, True]
    assert rig.store.get("seat") == "two"
    assert not rig.lock.locked()


@pytest.mark.feature("given-up-step-frees-placement-lock")
def test_a_given_up_step_that_never_held_the_lock_still_stores(rig: Rig) -> None:
    def work() -> None:
        rig.answer.wait(WAIT_S)
        rig.store.set("read", "late")

    assert run(GIVEN_UP, work, SHORT_S).abandoned
    rig.finish()
    assert rig.store.get("read") == "late"


@pytest.mark.feature("given-up-step-frees-placement-lock")
def test_a_given_up_placing_step_changes_no_agent(rig: Rig) -> None:
    runtime = SimpleNamespace(retire=Mock(), live_names=lambda: {"one"})
    fenced = controller.FencedRuntime(Mock(), SLUG, Mock(), runtime, "local")
    seen: list[set[str]] = []

    def work() -> None:
        seen.append(fenced.live_names())
        fenced.retire("agent")

    assert rig.late(work).abandoned
    rig.finish()
    assert seen == [{"one"}]
    runtime.retire.assert_not_called()


@pytest.mark.feature("given-up-step-frees-placement-lock")
def test_a_given_up_placing_step_reads_the_ledger_and_writes_nothing_to_it(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[Any] = []

    def call(slug: str, ops: Any = None) -> dict[str, Any]:
        calls.append(ops)
        return {}

    monkeypatch.setattr(ledger_client, "_ledger", lambda: SimpleNamespace(call=call, Missing=KeyError))
    client = ledger_client.LedgerClient()

    def work() -> None:
        client.state(SLUG)
        client.store_watchdog_copy(SLUG, "text", "an agent")

    assert rig.late(work).abandoned
    rig.finish()
    assert calls == [None]


@pytest.mark.feature("given-up-step-frees-placement-lock")
def test_a_placement_begun_ends_whole_and_holds_the_lock_until_then(rig: Rig) -> None:
    store = RedisStore(rig.store)
    store.create(SwarmConfig(SLUG, ".", 0, 0))
    spawning, started = Event(), Event()
    spawned: list[dict[str, int]] = []

    def spawn(*args: Any) -> Placed:
        spawning.set()
        rig.answer.wait(WAIT_S)
        return Placed("local:pane", "claude", launched_at=now_ms())

    runtime = SimpleNamespace(spawn=spawn, retire=Mock())

    def place() -> None:
        seat = seat_spawn.Seat("master", "master")
        seat_spawn.place_seat(SLUG, store.config(SLUG), store, runtime, seat, now_ms(), lambda record: {})

    def second() -> None:
        started.set()
        spawned.append(store.spawns(SLUG))

    assert rig.placing(GIVEN_UP, place, 3 * SHORT_S).abandoned
    assert spawning.is_set()
    follower = Thread(target=rig.placing, args=("next", second))
    follower.start()
    try:
        assert not started.wait(SHORT_S), "two steps placed at once"
    finally:
        rig.finish()
        follower.join(WAIT_S)
    assert spawned == [{"claude": 1}]
    runtime.retire.assert_not_called()


@pytest.mark.feature("given-up-step-frees-placement-lock")
@pytest.mark.parametrize("stores", [False, True])
def test_a_given_up_step_gives_its_store_lock_back(rig: Rig, stores: bool) -> None:
    def work() -> None:
        with rig.store.lock("critical", timeout=90):
            rig.answer.wait(WAIT_S)
            if stores:
                rig.store.set("seat", "late")

    assert rig.placing(GIVEN_UP, work, SHORT_S).abandoned
    rig.finish()
    assert rig.store.get("critical") is None
    assert rig.store.get("seat") is None
