"""A dispatcher is launched by a detached child, so its pass lets go of the placement lock while the launch runs."""

import json
import threading
from collections.abc import Callable
from contextlib import nullcontext
from importlib import import_module
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.swarm import controller, dispatch_seat, lease, seat_launch
from scripts.swarm.store import DISPATCH, RedisStore
from scripts.swarm.tick import SpawnError
from scripts.tick import registry
from scripts.tick.steps import placed
from tests.swarm.test_dispatch_seat import NOW, SLUG, doc, priority, seats, swarm
from tests.swarm.test_tick import FakeRuntime

SEAT_LAUNCH_SPAWN = True
SEAT = f"dispatcher@{SLUG}"
STARTED = f"started detached dispatch launch 4321 in seat {SEAT}"
WAIT_S = 10.0
LAUNCH_S = 60.0

pytestmark = pytest.mark.unit


class SlowRuntime(FakeRuntime):
    """A runtime whose launch stays inside ``spawn`` until the test lets it end."""

    def __init__(self) -> None:
        super().__init__()
        self.held = lease.Lease("host", 7, 999999)
        self.launching, self.release = threading.Event(), threading.Event()

    def spawn(self, config: Any, lane: str, name: str, task: dict[str, Any]) -> Any:
        self.launching.set()
        assert self.release.wait(LAUNCH_S), "the launch was never let go"
        return super().spawn(config, lane, name, task)


class Child:
    """Runs each detached launch a pass starts in a thread, on the store the pass uses."""

    def __init__(self, store: RedisStore) -> None:
        self.store = store
        self.started: list[threading.Thread] = []

    def popen(self, argv: list[str], **kwargs: Any) -> SimpleNamespace:
        assert kwargs["start_new_session"] is True
        slug, seat, token = argv[4:]
        thread = threading.Thread(target=seat_launch.run, args=(self.store, slug, seat, token), daemon=True)
        self.started.append(thread)
        thread.start()
        return SimpleNamespace(pid=4321)

    def join(self) -> None:
        for thread in self.started:
            thread.join(WAIT_S)
            assert not thread.is_alive()


@pytest.fixture
def store() -> RedisStore:
    return swarm()


@pytest.fixture
def runtime() -> SlowRuntime:
    return SlowRuntime()


@pytest.fixture
def child(store: RedisStore, runtime: SlowRuntime, monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> Child:
    found = Child(store)
    process = seat_launch.subprocess
    popen = SimpleNamespace(Popen=found.popen, DEVNULL=process.DEVNULL, STDOUT=process.STDOUT)
    monkeypatch.setattr(seat_launch, "subprocess", popen)
    monkeypatch.setattr(seat_launch, "SWARM_HOME", tmp_path)
    monkeypatch.setattr(seat_launch, "HerdrRuntime", Mock())
    monkeypatch.setattr(seat_launch, "deferring", lambda herdr: herdr)
    monkeypatch.setattr("scripts.swarm.master_fallback.launch_env", lambda environ: {})
    monkeypatch.setattr(import_module("scripts.swarm_v2.runtime.routed"), "routed", lambda herdr: herdr)
    monkeypatch.setattr(controller, "FencedRuntime", lambda *args: runtime)
    monkeypatch.setattr(controller, "deployment_for", lambda *args: None)
    monkeypatch.setattr(lease, "current", lambda store, slug: runtime.held)
    monkeypatch.setattr(lease, "held_pass", lambda store, slug, held: nullcontext())
    return found


def _pass(store: RedisStore, runtime: Any, found: dict[str, Any], now: int = NOW) -> list[str]:
    return dispatch_seat.run(SLUG, store.config(SLUG), store, runtime, found, now)


def _registered() -> Any:
    import_module("scripts.tick.steps.masters")
    return {step.name: step for step in registry.steps()}["dispatch seat"]


def _step_pass(store: RedisStore, runtime: Any, lock: Any) -> Callable[[], None]:
    """One run of the registered dispatch seat step with ``lock`` as the host placement lock."""
    step = _registered()
    tick = SimpleNamespace(
        PLACING=lock,
        panic=SimpleNamespace(state=lambda store, slug: None),
        skip_refused=lambda call, *args: call(*args),
    )
    state: dict[str, Any] = {
        "slug": SLUG,
        "config": store.config(SLUG),
        "store": store,
        "runtime": runtime,
        "doc": doc(priority()),
        "now_ms": NOW,
        "sleeping": False,
        "box": {},
    }

    def run() -> None:
        with placed(tick, step.placing):
            step.call(tick, state.get)

    return run


@pytest.mark.feature("dispatch-seat-launch-detached")
def test_a_slow_dispatcher_launch_does_not_hold_the_placement_lock(
    store: RedisStore, runtime: SlowRuntime, child: Child
) -> None:
    lock = threading.Lock()
    tick_pass = threading.Thread(target=_step_pass(store, runtime, lock), daemon=True)
    tick_pass.start()
    try:
        assert runtime.launching.wait(WAIT_S)
        assert lock.acquire(timeout=WAIT_S), "the pass holds the placement lock while the dispatcher starts"
        lock.release()
        assert runtime.spawned == []
    finally:
        runtime.release.set()
        tick_pass.join(WAIT_S)
        child.join()
    assert [lane for lane, _, _ in runtime.spawned] == [DISPATCH]


@pytest.mark.feature("dispatch-seat-launch-detached")
def test_a_pass_during_a_launch_neither_starts_wakes_nor_ends_the_dispatcher(
    store: RedisStore, runtime: SlowRuntime, child: Child
) -> None:
    assert _pass(store, runtime, doc(priority())) == [STARTED]
    try:
        assert runtime.launching.wait(WAIT_S)
        later = priority("pr2", "followups/f1", "Approve the lane cap")
        assert _pass(store, runtime, doc(priority(), later), NOW + 1) == []
        assert _pass(store, runtime, doc(), NOW + 2) == []
        [starting] = seats(store)
        assert starting.state == "starting"
        assert len(child.started) == 1
    finally:
        runtime.release.set()
        child.join()
    [seat] = seats(store)
    assert _pass(store, runtime, doc(priority()), NOW + 3) == [f"spawned dispatcher {seat.name} for 1 trigger"]
    assert _pass(store, runtime, doc(priority()), NOW + 4) == []
    assert len(runtime.spawned) == 1


@pytest.mark.feature("dispatch-seat-launch-detached")
def test_the_reservation_and_the_prompt_carry_the_open_triggers(
    store: RedisStore, runtime: SlowRuntime, child: Child
) -> None:
    found = dispatch_seat.triggers(doc(priority()), NOW)
    _pass(store, runtime, doc(priority()))
    try:
        assert runtime.launching.wait(WAIT_S)
        claim = json.loads(store.redis.get(seat_launch.key(store, SLUG, SEAT)))
        assert (claim["lane"], claim["name"], claim["epoch"]) == (DISPATCH, "dispatcher", 7)
        assert claim["payload"] == {"triggers": found}
    finally:
        runtime.release.set()
        child.join()
    assert runtime.tasks[0]["triggers"] == found


@pytest.mark.feature("dispatch-seat-launch-detached")
def test_a_failed_launch_is_reported_by_the_next_pass_and_tried_again(
    store: RedisStore, runtime: SlowRuntime, child: Child
) -> None:
    runtime.release.set()
    runtime.fail = True
    assert _pass(store, runtime, doc(priority())) == [STARTED]
    child.join()
    assert seats(store) == []
    runtime.fail = False
    assert _pass(store, runtime, doc(priority()), NOW + 1) == ["dispatcher spawn failed: herdr down", STARTED]
    child.join()
    [seat] = seats(store)
    assert _pass(store, runtime, doc(priority()), NOW + 2) == [f"spawned dispatcher {seat.name} for 1 trigger"]
    assert len(runtime.spawned) == 1


@pytest.mark.feature("dispatch-seat-launch-detached")
def test_a_launch_that_finds_no_room_says_the_dispatcher_waits(
    store: RedisStore, runtime: SlowRuntime, child: Child
) -> None:
    refused = "no hive has room, and the local machine runs 4 of its 4 agents"
    runtime.release.set()
    runtime.crash = SpawnError(refused, "unavailable")
    assert _pass(store, runtime, doc(priority())) == [STARTED]
    child.join()
    assert _pass(store, runtime, doc(priority()), NOW + 1) == [f"the dispatcher waits: {refused}", STARTED]
    child.join()
    assert seats(store) == []


@pytest.mark.feature("dispatch-seat-launch-detached")
def test_a_swarm_paused_during_a_launch_reports_its_result_and_starts_no_other(
    store: RedisStore, runtime: SlowRuntime, child: Child
) -> None:
    runtime.release.set()
    runtime.fail = True
    _pass(store, runtime, doc(priority()))
    child.join()
    store.update(SLUG, state="paused")
    assert _pass(store, runtime, doc(priority()), NOW + 1) == ["dispatcher spawn failed: herdr down"]
    assert len(child.started) == 1


@pytest.mark.feature("dispatch-seat-launch-detached")
def test_a_launch_that_outlives_its_reservation_gets_no_second_dispatcher(
    store: RedisStore, runtime: SlowRuntime, child: Child
) -> None:
    _pass(store, runtime, doc(priority()))
    try:
        assert runtime.launching.wait(WAIT_S)
        store.redis.delete(seat_launch.key(store, SLUG, SEAT))
        _pass(store, runtime, doc(priority()), NOW + 1)
        assert len(child.started) == 1
    finally:
        runtime.release.set()
        child.join()
    [seat] = seats(store)
    assert (len(runtime.spawned), seat.state) == (1, "working")


@pytest.mark.feature("dispatch-seat-launch-detached")
def test_a_launch_whose_child_was_killed_is_tried_again_once_its_reservation_ends(
    store: RedisStore, runtime: SlowRuntime, child: Child, monkeypatch: pytest.MonkeyPatch
) -> None:
    started = Mock(return_value=SimpleNamespace(pid=4321))
    monkeypatch.setattr(seat_launch.subprocess, "Popen", started)
    assert _pass(store, runtime, doc(priority())) == [STARTED]
    assert 0 < store.redis.pttl(seat_launch.key(store, SLUG, SEAT)) <= seat_launch.LIFETIME_MS
    assert _pass(store, runtime, doc(priority()), NOW + 1) == []
    store.redis.delete(seat_launch.key(store, SLUG, SEAT))
    assert _pass(store, runtime, doc(priority()), NOW + 2) == [STARTED]
    assert started.call_count == 2


@pytest.mark.feature("dispatch-seat-launch-detached")
def test_the_dispatch_step_stays_kept_and_placing_with_its_feature() -> None:
    step = _registered()
    assert (step.feature, step.kept, step.placing) == ("dispatch-seat-launch-detached", True, True)
