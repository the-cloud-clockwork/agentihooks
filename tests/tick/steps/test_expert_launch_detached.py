"""An expert is launched by a detached child, so its pass lets go of the placement lock while the launch runs."""

import json
import threading
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.swarm import expert_lineage, launch_lines, panic, seat_launch
from scripts.swarm.store import RedisStore
from scripts.swarm.tick import STARTUP_GRACE_MS, SpawnError
from scripts.tick import registry
from scripts.tick.steps import agents, placed
from tests.swarm.expert_fixture import MASTER, started, store
from tests.swarm.test_expert_seat import MINUTE, NOW, REFUSED, ROOM, experts, failure, go, handed_off, rows
from tests.swarm.test_tick import tasks
from tests.tick.steps.test_dispatch_launch_detached import WAIT_S, Child, SlowRuntime, child, runtime

SEAT_LAUNCH_SPAWN = True
SEAT = "expert-1@sw"
STARTED = f"started detached expert launch 4321 in seat {SEAT}"
_fixtures = (store, runtime, child)

pytestmark = pytest.mark.unit


def _registered() -> Any:
    return {step.name: step for step in registry.steps()}["expert seats"]


def _step_pass(store: RedisStore, runtime: Any, lock: Any) -> Callable[[], None]:
    """One run of the registered expert seats step with ``lock`` as the host placement lock."""
    step = _registered()
    state: dict[str, Any] = {
        "slug": "sw",
        "config": store.config("sw"),
        "store": store,
        "runtime": runtime,
        "now_ms": NOW,
        "box": {},
    }

    def run() -> None:
        with placed(SimpleNamespace(PLACING=lock), step.placing):
            step.call(None, state.get)

    return run


def _spawned(store: RedisStore, number: int = 1) -> str:
    [expert] = experts(store)
    return f"spawned expert {expert.name} on lineage expert-1 as its expert number {number}"


@pytest.mark.feature("expert-seat-launch-detached")
def test_a_slow_expert_launch_does_not_hold_the_placement_lock(
    store: RedisStore, runtime: SlowRuntime, child: Child
) -> None:
    started(store)
    lock = threading.Lock()
    tick_pass = threading.Thread(target=_step_pass(store, runtime, lock), daemon=True)
    tick_pass.start()
    try:
        assert runtime.launching.wait(WAIT_S)
        assert lock.acquire(timeout=WAIT_S), "the pass holds the placement lock while the expert starts"
        lock.release()
        assert runtime.spawned == []
    finally:
        runtime.release.set()
        tick_pass.join(WAIT_S)
        child.join()
    assert [lane for lane, _, _ in runtime.spawned] == ["expert"]


@pytest.mark.feature("expert-seat-launch-detached")
def test_a_pass_during_a_launch_starts_no_second_expert_and_the_next_one_reports_it_once(
    store: RedisStore, runtime: SlowRuntime, child: Child
) -> None:
    started(store)
    assert go(store, runtime) == [STARTED]
    try:
        assert runtime.launching.wait(WAIT_S)
        claim = json.loads(store.redis.get(seat_launch.key(store, "sw", SEAT)))
        assert (claim["lane"], claim["name"], claim["epoch"]) == ("expert", "expert-1", 7)
        assert go(store, runtime, NOW + 1) == []
        [starting] = experts(store)
        assert (starting.state, len(child.started)) == ("starting", 1)
    finally:
        runtime.release.set()
        child.join()
    assert go(store, runtime, NOW + 2) == [_spawned(store)]
    assert go(store, runtime, NOW + 3) == []
    assert len(runtime.spawned) == 1


@pytest.mark.feature("expert-seat-launch-detached")
def test_a_failed_launch_is_reported_with_its_reason_by_the_next_pass_and_tried_again(
    store: RedisStore, runtime: SlowRuntime, child: Child
) -> None:
    started(store)
    runtime.release.set()
    runtime.crash = SpawnError(REFUSED, "unavailable")
    assert go(store, runtime) == [STARTED]
    child.join()
    assert experts(store) == []
    assert failure(store)["reason"] == REFUSED
    runtime.crash = None
    assert go(store, runtime, NOW + MINUTE) == [f"expert spawn failed on lineage expert-1: {REFUSED}", STARTED]
    child.join()
    assert failure(store) == {}
    assert go(store, runtime, NOW + 2 * MINUTE) == [_spawned(store)]
    assert len(runtime.spawned) == 1


@pytest.mark.feature("expert-seat-launch-detached")
def test_a_successor_launch_that_finds_no_room_waits_and_hands_its_transfer_back(
    store: RedisStore, runtime: SlowRuntime, child: Child
) -> None:
    started(store)
    runtime.release.set()
    go(store, runtime)
    child.join()
    first = _spawned(store)
    row = handed_off(store, experts(store)[0])
    runtime.crash = SpawnError(ROOM, "unavailable")
    assert go(store, runtime, NOW + MINUTE) == [first, STARTED]
    child.join()
    [kept] = rows(store)
    assert (kept["id"], kept["successor"], kept["binding"]) == (row["id"], "", {"state": "pending"})
    assert expert_lineage.launch_waits(store, "sw")["expert-1"]["reason"] == ROOM
    runtime.crash = None
    assert go(store, runtime, NOW + 2 * MINUTE) == [f"lineage expert-1 waits: {ROOM}", STARTED]
    child.join()
    assert go(store, runtime, NOW + 3 * MINUTE) == [_spawned(store, 2)]


@pytest.mark.feature("expert-seat-launch-detached")
def test_a_launch_that_outlives_its_reservation_gets_no_second_expert(
    store: RedisStore, runtime: SlowRuntime, child: Child
) -> None:
    started(store)
    go(store, runtime)
    try:
        assert runtime.launching.wait(WAIT_S)
        store.redis.delete(seat_launch.key(store, "sw", SEAT))
        assert go(store, runtime, NOW + 1) == []
        assert len(child.started) == 1
    finally:
        runtime.release.set()
        child.join()
    [expert] = experts(store)
    assert (len(runtime.spawned), expert.state) == (1, "working")


@pytest.mark.feature("expert-seat-launch-detached")
def test_the_reap_keeps_an_expert_whose_launch_outlives_the_start_grace(
    store: RedisStore, runtime: SlowRuntime, child: Child
) -> None:
    for agent in store.agents("sw"):
        store.drop_agent("sw", agent.name)
    started(store)
    go(store, runtime)
    try:
        assert runtime.launching.wait(WAIT_S)
        [starting] = experts(store)
        late = starting.started_at + STARTUP_GRACE_MS + 1
        ledger = tasks()
        assert agents._reap("sw", store, ledger, runtime, ledger.rows, late) == []
        assert experts(store) == [starting]
    finally:
        runtime.release.set()
        child.join()
    assert [expert.state for expert in experts(store)] == ["working"]


@pytest.mark.feature("expert-seat-launch-detached")
def test_a_launch_whose_child_was_killed_is_tried_again_once_its_reservation_ends(
    store: RedisStore, runtime: SlowRuntime, child: Child, monkeypatch: pytest.MonkeyPatch
) -> None:
    started(store)
    popen = Mock(return_value=SimpleNamespace(pid=4321))
    monkeypatch.setattr(seat_launch.subprocess, "Popen", popen)
    assert go(store, runtime) == [STARTED]
    assert 0 < store.redis.pttl(seat_launch.key(store, "sw", SEAT)) <= seat_launch.LIFETIME_MS
    assert go(store, runtime, NOW + 1) == []
    store.redis.delete(seat_launch.key(store, "sw", SEAT))
    assert go(store, runtime, NOW + 2) == [STARTED]
    assert popen.call_count == 2


@pytest.mark.feature("expert-seat-launch-detached")
def test_an_expert_whose_lineage_stops_during_its_launch_is_ended_once_the_launch_is_over(
    store: RedisStore, runtime: SlowRuntime, child: Child
) -> None:
    started(store)
    go(store, runtime)
    try:
        assert runtime.launching.wait(WAIT_S)
        expert_lineage.stop(store, "sw", "expert-1", MASTER, "superseded", NOW)
        assert go(store, runtime, NOW + 1) == []
        assert [expert.state for expert in experts(store)] == ["starting"]
    finally:
        runtime.release.set()
        child.join()
    [expert] = experts(store)
    ended = f"ended expert {expert.name}: lineage expert-1 is stopped"
    assert go(store, runtime, NOW + 2) == [_spawned(store), ended]
    assert [expert.state for expert in experts(store)] == ["finished"]


def _stop(store: RedisStore, runtime: SlowRuntime, monkeypatch: pytest.MonkeyPatch) -> None:
    expert_lineage.stop(store, "sw", "expert-1", MASTER, "superseded", NOW)


def _pause(store: RedisStore, runtime: SlowRuntime, monkeypatch: pytest.MonkeyPatch) -> None:
    store.update("sw", state="paused")


def _panic(store: RedisStore, runtime: SlowRuntime, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(panic, "state", lambda *args: "engaged")


def _fill(store: RedisStore, runtime: SlowRuntime, monkeypatch: pytest.MonkeyPatch) -> None:
    runtime.full = True


@pytest.mark.feature("expert-seat-launch-detached")
@pytest.mark.parametrize(
    ("change", "line"),
    [
        (_stop, "expert launch skipped on lineage expert-1: it is stopped"),
        (_pause, "expert launch skipped on lineage expert-1: the swarm is paused"),
        (_panic, "expert launch skipped on lineage expert-1: the swarm is in panic"),
        (_fill, "no session slot for the expert of lineage expert-1, waiting"),
    ],
)
def test_a_child_places_nothing_when_its_launch_no_longer_fits(
    store: RedisStore, runtime: SlowRuntime, child: Child, monkeypatch: pytest.MonkeyPatch, change: Any, line: str
) -> None:
    started(store)
    popen = Mock(return_value=SimpleNamespace(pid=4321))
    monkeypatch.setattr(seat_launch.subprocess, "Popen", popen)
    go(store, runtime)
    change(store, runtime, monkeypatch)
    slug, seat, token = popen.call_args.args[0][4:]
    assert seat_launch.run(store, slug, seat, token) == [line]
    assert (runtime.launching.is_set(), experts(store)) == (False, [])
    assert expert_lineage.launches(store, "sw", "expert-1") == 0
    assert seat_launch.reserved(store, "sw") == set()


@pytest.mark.feature("expert-seat-launch-detached")
def test_the_step_starts_no_launch_while_panic_holds(
    store: RedisStore, runtime: SlowRuntime, child: Child, monkeypatch: pytest.MonkeyPatch
) -> None:
    started(store)
    runtime.release.set()
    monkeypatch.setattr(panic, "state", lambda *args: "engaged")
    _step_pass(store, runtime, threading.Lock())()
    assert (child.started, seat_launch.reserved(store, "sw"), experts(store)) == ([], set(), [])


@pytest.mark.feature("expert-seat-launch-detached")
def test_the_expert_step_stays_placing_and_writes_the_launch_lines_of_its_lane() -> None:
    step = _registered()
    assert step.placing is True
    assert launch_lines.domain("expert") in step.writes
