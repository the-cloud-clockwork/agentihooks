"""Slave seat and master fill launches reserve their seat, start a detached child and report on the next pass."""

import json
import re
from contextlib import nullcontext
from importlib import import_module
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.swarm import launch_lines, lease, seat_crons, seat_launch
from scripts.swarm.store import MASTER, SLAVE, AgentRecord, RedisStore, SwarmConfig
from scripts.swarm_v2 import master_fill, slave_seats
from scripts.swarm_v2.masters import MasterSeats
from scripts.tick import registry
from tests.swarm.test_tick import FakeRuntime

SEAT_LAUNCH_SPAWN = True
SLUG = "sw"
FRONT = f"master@{SLUG}"
SLAVE_SEAT = f"slave@{SLUG}"
SECOND = f"master-2@{SLUG}"
SLAVE_FEATURE = "slave-seat-launch-detached"
MASTER_FEATURE = "master-fill-launch-detached"


@pytest.fixture
def store() -> RedisStore:
    from tests.store_double import StoreDouble

    swarm = RedisStore(StoreDouble())
    swarm.create(SwarmConfig(SLUG, "/repo", max_eng=2, max_ci=1))
    return swarm


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> list[tuple[list[str], dict[str, Any]]]:
    started: list[tuple[list[str], dict[str, Any]]] = []

    def spawn(argv: list[str], **kwargs: Any) -> SimpleNamespace:
        started.append((argv, kwargs))
        return SimpleNamespace(pid=4321)

    monkeypatch.setattr(seat_launch, "SWARM_HOME", tmp_path / "nested" / "swarm-home")
    monkeypatch.setattr("scripts.swarm.master_fallback.launch_env", lambda environ: {"PATH": "/safe/bin"})
    monkeypatch.setattr(
        seat_launch,
        "subprocess",
        SimpleNamespace(Popen=spawn, DEVNULL=seat_launch.subprocess.DEVNULL, STDOUT=seat_launch.subprocess.STDOUT),
    )
    return started


def _held_runtime(**fields: Any) -> SimpleNamespace:
    return SimpleNamespace(held=lease.Lease("host", 7, 999999), **fields)


def _start(store: RedisStore, lane: str = SLAVE, seat: str = "slave", payload: Any = None) -> list[str]:
    return seat_launch.start(
        SLUG,
        store.config(SLUG),
        store,
        _held_runtime(),
        seat_launch.SeatClaim(lane, seat, payload or {"master": "m1"}),
        1,
    )


def _token(store: RedisStore, seat: str = SLAVE_SEAT) -> str:
    return json.loads(store.redis.get(seat_launch.key(store, SLUG, seat)))["token"]


def _reported(store: RedisStore, lane: str) -> list[str]:
    return launch_lines.reporting(store, SLUG, lane, list)


def _hold_master(store: RedisStore, name: str = "sw-master-1") -> AgentRecord:
    master = AgentRecord(
        name, MASTER, MASTER, seat=FRONT, harness="claude", model="opus", effort="high", state="working"
    )
    store.put_agent(SLUG, master)
    store.seats.occupy(FRONT, name, at=1)
    return master


@pytest.mark.feature("slave-seat-launch-detached")
def test_a_seat_is_reserved_before_its_child_starts_and_a_second_pass_does_not_duplicate_it(
    store: RedisStore, calls: list[tuple[list[str], dict[str, Any]]]
) -> None:
    assert _start(store) == [f"started detached slave launch 4321 in seat {SLAVE_SEAT}"]
    ((argv, options),) = calls
    assert argv[1:4] == ["-P", "-m", seat_launch.MODULE]
    assert argv[4:] == [SLUG, SLAVE_SEAT, _token(store)]
    assert seat_launch.key(store, SLUG, SLAVE_SEAT) == store.key(SLUG, "seat-launch", SLAVE_SEAT)
    reservation = json.loads(store.redis.get(store.key(SLUG, "seat-launch", SLAVE_SEAT)))
    assert re.fullmatch("[0-9a-f]{32}", reservation["token"])
    assert reservation == {
        "token": argv[6],
        "epoch": 7,
        "lane": SLAVE,
        "name": "slave",
        "payload": {"master": "m1"},
        "at": 1,
    }
    assert options["start_new_session"] is True
    assert options["stdin"] == seat_launch.subprocess.DEVNULL
    assert options["stderr"] == seat_launch.subprocess.STDOUT
    assert options["env"] == {"PATH": "/safe/bin"}
    assert options["stdout"].name.endswith(f"/{SLUG}/seat-launch.log")
    assert options["stdout"].closed
    assert 0 < store.redis.pttl(seat_launch.key(store, SLUG, SLAVE_SEAT)) <= seat_launch.LIFETIME_MS
    assert _start(store) == []
    assert len(calls) == 1
    assert seat_launch.reserved(store, SLUG) == {SLAVE_SEAT}


@pytest.mark.feature("slave-seat-launch-detached")
def test_a_reserved_seat_counts_as_taken_for_slaves_and_masters(
    store: RedisStore, calls: list[tuple[list[str], dict[str, Any]]]
) -> None:
    _start(store)
    _start(store, MASTER, "master-2", {"owns": [], "masters": 2})
    assert SLAVE_SEAT in slave_seats.taken_slave_seats(store, SLUG, set())
    assert SECOND in master_fill.taken_seats(store, SLUG, set())
    store.redis.delete(seat_launch.key(store, SLUG, SLAVE_SEAT))
    assert seat_launch.reserved(store, SLUG) == {SECOND}
    assert store.redis.sismember(seat_launch.index(store, SLUG), SLAVE_SEAT)
    assert SLAVE_SEAT not in slave_seats.taken_slave_seats(store, SLUG, set())
    _start(store)
    assert seat_launch.reserved(store, SLUG) == {SLAVE_SEAT, SECOND}


@pytest.mark.feature("slave-seat-launch-detached")
def test_the_launch_index_and_result_keys_belong_to_their_swarm_and_lane(store: RedisStore) -> None:
    assert seat_launch.index(store, SLUG) == store.key(SLUG, "seat-launches")
    assert seat_launch.results_key(store, SLUG, SLAVE) == store.key(SLUG, "seat-launch-results", SLAVE)


@pytest.mark.feature("slave-seat-launch-detached")
def test_the_next_pass_reads_every_queued_result_once(store: RedisStore) -> None:
    queued = store.key(SLUG, "seat-launch-results", SLAVE)
    for lines in (["one"], ["two", "three"], ["four"]):
        store.redis.rpush(queued, json.dumps(lines))
    assert _reported(store, SLAVE) == ["one", "two", "three", "four"]
    assert not store.redis.exists(queued)
    assert _reported(store, SLAVE) == []


@pytest.mark.feature("slave-seat-launch-detached")
def test_slave_seats_run_reports_an_earlier_result_beside_a_new_launch(
    store: RedisStore, calls: list[tuple[list[str], dict[str, Any]]], monkeypatch: pytest.MonkeyPatch
) -> None:
    master = _hold_master(store)
    monkeypatch.setattr(seat_crons, "on_slave_placed", lambda *args: None)

    def never(*args: Any) -> None:
        raise AssertionError("the pass must not spawn")

    runtime = _held_runtime(live_names=lambda: {master.name}, has_capacity=lambda config: True, spawn=never)
    store.redis.rpush(seat_launch.results_key(store, SLUG, SLAVE), json.dumps(["earlier slave launch failed"]))
    assert slave_seats.run(SLUG, store.config(SLUG), store, runtime, {}, 5) == [
        "earlier slave launch failed",
        f"started detached slave launch 4321 in seat {SLAVE_SEAT}",
    ]
    assert len(calls) == 1


@pytest.mark.feature("slave-seat-launch-detached")
def test_a_failed_process_start_releases_its_reservation(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    monkeypatch.setattr(seat_launch, "SWARM_HOME", tmp_path)

    def fail(*args: Any, **kwargs: Any) -> None:
        raise OSError("no process")

    monkeypatch.setattr(seat_launch.subprocess, "Popen", fail)
    with pytest.raises(OSError, match="no process"):
        _start(store)
    assert seat_launch.reserved(store, SLUG) == set()
    assert store.redis.get(seat_launch.key(store, SLUG, SLAVE_SEAT)) is None


@pytest.mark.feature("slave-seat-launch-detached")
def test_a_late_child_cannot_release_another_reservation(
    store: RedisStore, calls: list[tuple[list[str], dict[str, Any]]]
) -> None:
    _start(store)
    reservation = store.redis.get(seat_launch.key(store, SLUG, SLAVE_SEAT))
    seat_launch.release(store, SLUG, SLAVE_SEAT, json.dumps({"token": "other", "lane": SLAVE}), ["late"])
    assert store.redis.get(seat_launch.key(store, SLUG, SLAVE_SEAT)) == reservation
    assert seat_launch.run(store, SLUG, SLAVE_SEAT, "other token") == []
    assert seat_launch.reserved(store, SLUG) == {SLAVE_SEAT}
    assert _reported(store, SLAVE) == []


@pytest.mark.feature("slave-seat-launch-detached")
def test_a_child_with_an_old_controller_epoch_refuses_and_the_next_pass_reports_it(
    store: RedisStore, calls: list[tuple[list[str], dict[str, Any]]], monkeypatch: pytest.MonkeyPatch
) -> None:
    _start(store)
    _start(store, MASTER, "master-2", {"owns": [], "masters": 2})
    monkeypatch.setattr(lease, "current", lambda *args: lease.Lease("other", 8, 999999))
    place = Mock()
    monkeypatch.setattr(seat_launch, "place", place)
    refused = [f"slave launch refused in seat {SLAVE_SEAT}: the controller lease changed before dispatch"]
    assert seat_launch.run(store, SLUG, SLAVE_SEAT, _token(store)) == refused
    place.assert_not_called()
    assert seat_launch.reserved(store, SLUG) == {SECOND}
    assert _reported(store, SLAVE) == refused
    assert _reported(store, SLAVE) == []
    assert _reported(store, MASTER) == []


@pytest.mark.feature("slave-seat-launch-detached")
def test_a_child_whose_swarm_began_stopping_places_nothing_and_the_next_pass_reports_it(
    store: RedisStore, calls: list[tuple[list[str], dict[str, Any]]], monkeypatch: pytest.MonkeyPatch
) -> None:
    _start(store)
    monkeypatch.setattr(lease, "current", lambda *args: lease.Lease("host", 7, 999999))
    monkeypatch.setattr(store, "config", lambda slug: SimpleNamespace(state="stopping"))
    place = Mock()
    monkeypatch.setattr(seat_launch, "place", place)
    skipped = [f"slave launch skipped in seat {SLAVE_SEAT}: the swarm is stopping"]
    assert seat_launch.run(store, SLUG, SLAVE_SEAT, _token(store)) == skipped
    place.assert_not_called()
    assert seat_launch.reserved(store, SLUG) == set()
    assert _reported(store, SLAVE) == skipped


@pytest.mark.feature("slave-seat-launch-detached")
def test_a_child_that_raises_releases_its_reservation_and_the_next_pass_reports_it(
    store: RedisStore, calls: list[tuple[list[str], dict[str, Any]]], monkeypatch: pytest.MonkeyPatch
) -> None:
    _start(store)

    def failure(*args: Any) -> None:
        raise RuntimeError("lease read failed")

    monkeypatch.setattr(lease, "current", failure)
    with pytest.raises(RuntimeError, match="lease read failed"):
        seat_launch.run(store, SLUG, SLAVE_SEAT, _token(store))
    assert seat_launch.reserved(store, SLUG) == set()
    assert _reported(store, SLAVE) == [f"slave launch failed in seat {SLAVE_SEAT}: lease read failed"]
    result = store.key(SLUG, "seat-launch-results", SLAVE)
    assert store.redis.exists(result) == 0


@pytest.mark.feature("slave-seat-launch-detached")
@pytest.mark.parametrize("state", ["stopping", "stopped"])
def test_a_stopping_swarm_starts_no_child(
    store: RedisStore, calls: list[tuple[list[str], dict[str, Any]]], state: str
) -> None:
    config = SimpleNamespace(state=state)
    assert (
        seat_launch.start(
            SLUG, config, store, _held_runtime(), seat_launch.SeatClaim(SLAVE, "slave", {"master": "m1"}), 1
        )
        == []
    )
    assert calls == []
    assert seat_launch.reserved(store, SLUG) == set()


@pytest.mark.feature("slave-seat-launch-detached")
def test_a_runtime_without_a_held_lease_reserves_with_no_epoch(
    store: RedisStore, calls: list[tuple[list[str], dict[str, Any]]]
) -> None:
    claim = seat_launch.SeatClaim(SLAVE, "slave", {"master": "m1"})
    assert seat_launch.start(SLUG, store.config(SLUG), store, SimpleNamespace(), claim, 1) == [
        f"started detached slave launch 4321 in seat {SLAVE_SEAT}"
    ]
    assert json.loads(store.redis.get(seat_launch.key(store, SLUG, SLAVE_SEAT)))["epoch"] is None


@pytest.mark.feature("slave-seat-launch-detached")
def test_the_child_places_its_seat_under_the_controller_lease_and_the_next_pass_reads_it(
    store: RedisStore, calls: list[tuple[list[str], dict[str, Any]]], monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.swarm import controller

    routed = import_module("scripts.swarm_v2.runtime.routed")
    held = lease.Lease("host", 7, 999999)
    payload = {"master": "sw-master-1"}
    seat_launch.start(
        SLUG, store.config(SLUG), store, _held_runtime(), seat_launch.SeatClaim(SLAVE, "slave", payload), 1
    )
    herdr, deferred, routed_runtime, fenced, deployment = object(), object(), object(), object(), object()
    held_pass = Mock(return_value=nullcontext())
    deferring = Mock(return_value=deferred)
    routing = Mock(return_value=routed_runtime)
    fencing = Mock(return_value=fenced)
    deployment_for = Mock(return_value=deployment)
    place = Mock(return_value="spawned slave sw-slave-1 in seat slave@sw")
    current, clock = Mock(return_value=held), Mock(return_value=55)
    monkeypatch.setattr(lease, "current", current)
    monkeypatch.setattr(lease, "held_pass", held_pass)
    monkeypatch.setattr(lease, "now_ms", clock)
    monkeypatch.setattr(seat_launch, "HerdrRuntime", lambda: herdr)
    monkeypatch.setattr(seat_launch, "deferring", deferring)
    monkeypatch.setattr(routed, "routed", routing)
    monkeypatch.setattr(controller, "FencedRuntime", fencing)
    monkeypatch.setattr(controller, "deployment_for", deployment_for)
    monkeypatch.setattr(seat_launch, "place", place)
    config = store.config(SLUG)
    assert seat_launch.run(store, SLUG, SLAVE_SEAT, _token(store)) == ["spawned slave sw-slave-1 in seat slave@sw"]
    current.assert_called_once_with(store, SLUG)
    clock.assert_called_once_with(store)
    held_pass.assert_called_once_with(store, SLUG, held)
    deferring.assert_called_once_with(herdr)
    routing.assert_called_once_with(herdr=deferred)
    deployment_for.assert_called_once_with(config, seat_launch.os.environ)
    fencing.assert_called_once_with(store, SLUG, held, routed_runtime, deployment)
    place.assert_called_once_with(SLUG, config, store, fenced, seat_launch.SeatClaim(SLAVE, "slave", payload), 55)
    assert seat_launch.reserved(store, SLUG) == set()
    assert _reported(store, SLAVE) == ["spawned slave sw-slave-1 in seat slave@sw"]


@pytest.mark.feature("slave-seat-launch-detached")
def test_place_sends_each_lane_to_its_own_child_body(store: RedisStore, monkeypatch: pytest.MonkeyPatch) -> None:
    slave, master = Mock(return_value="slave placed"), Mock(return_value="master placed")
    monkeypatch.setattr(slave_seats, "launch", slave)
    monkeypatch.setattr(master_fill, "launch", master)
    config, runtime = store.config(SLUG), object()
    assert (
        seat_launch.place(SLUG, config, store, runtime, seat_launch.SeatClaim(SLAVE, "slave", {"master": "m1"}), 3)
        == "slave placed"
    )
    assert (
        seat_launch.place(SLUG, config, store, runtime, seat_launch.SeatClaim(MASTER, "master-2", {"owns": []}), 4)
        == "master placed"
    )
    slave.assert_called_once_with(SLUG, config, store, runtime, "slave", {"master": "m1"}, 3)
    master.assert_called_once_with(SLUG, config, store, runtime, "master-2", {"owns": []}, 4)


@pytest.mark.feature("slave-seat-launch-detached")
def test_slave_seats_run_starts_a_detached_launch_and_the_next_pass_returns_its_result(
    store: RedisStore, calls: list[tuple[list[str], dict[str, Any]]], monkeypatch: pytest.MonkeyPatch
) -> None:
    master = _hold_master(store)
    monkeypatch.setattr(seat_crons, "on_slave_placed", lambda *args: None)

    def never(*args: Any) -> None:
        raise AssertionError("the pass must not spawn")

    runtime = _held_runtime(live_names=lambda: {master.name}, has_capacity=lambda config: True, spawn=never)
    config = store.config(SLUG)
    assert slave_seats.run(SLUG, config, store, runtime, {}, 5) == [
        f"started detached slave launch 4321 in seat {SLAVE_SEAT}"
    ]
    claim = json.loads(store.redis.get(seat_launch.key(store, SLUG, SLAVE_SEAT)))
    assert (claim["lane"], claim["name"], claim["payload"]) == (
        SLAVE,
        "slave",
        {"title": f"slave of master {master.name}", "master": master.name},
    )
    assert slave_seats.run(SLUG, config, store, runtime, {}, 6) == []
    assert len(calls) == 1
    reservation = store.redis.get(seat_launch.key(store, SLUG, SLAVE_SEAT))
    store.put_agent(SLUG, AgentRecord("sw-slave-1", SLAVE, "slave", seat=SLAVE_SEAT, state="starting"))
    seat_launch.release(store, SLUG, SLAVE_SEAT, reservation, ["spawned slave sw-slave-1 in seat slave@sw"])
    assert slave_seats.run(SLUG, config, store, runtime, {}, 7) == ["spawned slave sw-slave-1 in seat slave@sw"]
    assert len(calls) == 1


@pytest.mark.feature("slave-seat-launch-detached")
def test_the_slave_child_places_through_the_place_body_while_its_master_holds_the_seat(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    master = _hold_master(store)
    placed: list[tuple[Any, ...]] = []

    def fake_place(*args: Any) -> tuple[str, bool]:
        placed.append(args)
        return "placed!", False

    monkeypatch.setattr(slave_seats, "_place", fake_place)
    config, runtime = store.config(SLUG), SimpleNamespace(has_capacity=lambda config: True)
    assert slave_seats.launch(SLUG, config, store, runtime, "slave", {"master": master.name}, 9) == "placed!"
    ((slug, cfg, swarm, used, bare, record, now),) = placed
    assert (slug, cfg, swarm, used, bare, record.name, now) == (SLUG, config, store, runtime, "slave", master.name, 9)


@pytest.mark.feature("slave-seat-launch-detached")
def test_the_slave_child_rechecks_the_session_slot_and_placement_before_it_places(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    master = _hold_master(store)
    placed = Mock(return_value=("placed!", False))
    monkeypatch.setattr(slave_seats, "_place", placed)
    config, payload = store.config(SLUG), {"master": master.name}
    full = SimpleNamespace(has_capacity=lambda seen: False)
    assert slave_seats.launch(SLUG, config, store, full, "slave", payload, 9) == "placed!"
    placed.side_effect = AssertionError("must not place")
    asked: list[tuple[str, dict[str, Any]]] = []

    def refusal(lane: str, task: dict[str, Any]) -> str:
        asked.append((lane, task))
        return "held elsewhere"

    elsewhere = SimpleNamespace(has_capacity=lambda config: True, placement_refusal=refusal)
    assert slave_seats.launch(SLUG, config, store, elsewhere, "slave", payload, 9) == "held elsewhere"
    assert asked == [(SLAVE, {"id": "slave", "seat": SLAVE_SEAT})]


@pytest.mark.feature("slave-seat-launch-detached")
@pytest.mark.parametrize("named", ["sw-master-9", "sw-master-1"])
def test_the_slave_child_refuses_when_its_master_no_longer_holds_the_seat(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch, named: str
) -> None:
    if named == "sw-master-1":
        store.put_agent(SLUG, AgentRecord(named, MASTER, MASTER, seat=FRONT, state="working"))
    else:
        _hold_master(store)
    monkeypatch.setattr(slave_seats, "_place", Mock(side_effect=AssertionError("must not place")))
    assert slave_seats.launch(SLUG, store.config(SLUG), store, object(), "slave", {"master": named}, 9) == (
        f"slave launch refused in seat {SLAVE_SEAT}: master {named} no longer holds its seat"
    )


@pytest.mark.feature("master-fill-launch-detached")
def test_master_fill_run_starts_a_detached_launch_per_empty_seat_with_its_owned_items(
    store: RedisStore, calls: list[tuple[list[str], dict[str, Any]]]
) -> None:
    seats = MasterSeats(store.redis)
    seats.set_count(SLUG, 3)
    seats.own_hive(SLUG, "anton-1", SECOND)
    doc = {"phases": [{"id": "p1"}, {"id": "p2"}]}
    owners = seats.owners(SLUG, doc)

    def never(*args: Any) -> None:
        raise AssertionError("the pass must not spawn")

    runtime = _held_runtime(live_names=set, has_capacity=lambda config: True, spawn=never)
    config = store.config(SLUG)
    assert master_fill.run(SLUG, config, store, runtime, doc, 5) == [
        f"started detached master launch 4321 in seat {SECOND}",
        f"started detached master launch 4321 in seat master-3@{SLUG}",
    ]
    claim = json.loads(store.redis.get(seat_launch.key(store, SLUG, SECOND)))
    owned = sorted(item for item, owner in owners.items() if owner == SECOND)
    assert "hives/anton-1" in owned
    assert (claim["lane"], claim["name"], claim["payload"]) == (MASTER, "master-2", {"owns": owned, "masters": 3})
    assert master_fill.run(SLUG, config, store, runtime, doc, 6) == []
    reservation = store.redis.get(seat_launch.key(store, SLUG, SECOND))
    seat_launch.release(store, SLUG, SECOND, reservation, ["spawned master sw-master-2 in seat master-2@sw"])
    store.put_agent(SLUG, AgentRecord("sw-master-2", MASTER, "master-2", seat=SECOND, state="starting", started_at=6))
    assert master_fill.run(SLUG, config, store, runtime, doc, 7) == ["spawned master sw-master-2 in seat master-2@sw"]
    assert len(calls) == 2


@pytest.mark.feature("master-fill-launch-detached")
def test_the_master_child_places_its_seat_from_the_payload(store: RedisStore) -> None:
    MasterSeats(store.redis).set_count(SLUG, 2)
    runtime = FakeRuntime()
    payload = {"owns": ["hives/anton-1", "p1"], "masters": 2}
    store.put_handoff(SLUG, "master-2", "seat handoff")
    action = master_fill.launch(SLUG, store.config(SLUG), store, runtime, "master-2", payload, 5)
    ((name, task),) = runtime.masters
    assert action == f"spawned master {name} in seat {SECOND}"
    assert (task["id"], task["owns"], task["masters"]) == ("master-2", ["hives/anton-1", "p1"], 2)
    assert store.handoff(SLUG, "master-2") == ""


@pytest.mark.feature("master-fill-launch-detached")
def test_the_master_child_skips_a_seat_that_left_the_master_count_after_the_pass(store: RedisStore) -> None:
    MasterSeats(store.redis).set_count(SLUG, 1)
    runtime = FakeRuntime()
    payload = {"owns": [], "masters": 2}
    action = master_fill.launch(SLUG, store.config(SLUG), store, runtime, "master-2", payload, 5)
    assert action == f"master launch skipped in seat {SECOND}: the seat left the master count"
    assert runtime.masters == []
    assert store.agents(SLUG) == []


@pytest.mark.feature("master-fill-launch-detached")
def test_a_reserved_master_child_skips_a_seat_the_shrinking_pass_no_longer_fills(
    store: RedisStore, calls: list[tuple[list[str], dict[str, Any]]]
) -> None:
    seats = MasterSeats(store.redis)
    seats.set_count(SLUG, 3)
    doc: dict[str, Any] = {"phases": []}

    def never(*args: Any) -> None:
        raise AssertionError("the pass must not spawn")

    runtime = _held_runtime(live_names=set, has_capacity=lambda config: True, spawn=never)
    config = store.config(SLUG)
    third = f"master-3@{SLUG}"
    assert master_fill.run(SLUG, config, store, runtime, doc, 5) == [
        f"started detached master launch 4321 in seat {SECOND}",
        f"started detached master launch 4321 in seat {third}",
    ]
    assert master_fill.run(SLUG, config, store, runtime, doc, 6, 2) == []
    fake = FakeRuntime()
    action = master_fill.launch(SLUG, config, store, fake, "master-3", {"owns": [], "masters": 3}, 7)
    assert action == f"master launch skipped in seat {third}: the seat left the master count"
    assert fake.masters == []
    assert seats.count(SLUG) == 3
    assert len(calls) == 2


@pytest.mark.feature("master-fill-launch-detached")
def test_the_master_child_skips_a_retired_seat_still_inside_the_count(store: RedisStore) -> None:
    seats = MasterSeats(store.redis)
    seats.set_count(SLUG, 3)
    seats.retire(SLUG, SECOND, 4)
    runtime = FakeRuntime()
    action = master_fill.launch(SLUG, store.config(SLUG), store, runtime, "master-2", {"owns": [], "masters": 3}, 5)
    assert action == f"master launch skipped in seat {SECOND}: the seat left the master count"
    assert runtime.masters == []


@pytest.mark.feature("master-fill-launch-detached")
def test_the_master_child_rechecks_the_session_slot_and_records_its_refusal(store: RedisStore) -> None:
    from scripts.swarm import master_refusals

    MasterSeats(store.redis).set_count(SLUG, 2)
    runtime = FakeRuntime(full=True)
    payload = {"owns": [], "masters": 2}
    action = master_fill.launch(SLUG, store.config(SLUG), store, runtime, "master-2", payload, 5)
    assert action == "no session slot for the master, waiting"
    assert runtime.masters == []
    assert [row["reason"] for row in master_refusals.read(store, SLUG, "master-2")] == [action]


@pytest.mark.feature("master-fill-launch-detached")
def test_the_master_child_rechecks_placement_and_records_its_refusal(store: RedisStore) -> None:
    from scripts.swarm import master_refusals

    MasterSeats(store.redis).set_count(SLUG, 2)
    asked: list[tuple[str, dict[str, Any]]] = []

    def refusal(lane: str, task: dict[str, Any]) -> str:
        asked.append((lane, task))
        return "held elsewhere"

    runtime = FakeRuntime()
    runtime.placement_refusal = refusal  # pyright: ignore[reportAttributeAccessIssue]
    action = master_fill.launch(SLUG, store.config(SLUG), store, runtime, "master-2", {"owns": [], "masters": 2}, 5)
    assert action == "held elsewhere"
    assert asked == [(MASTER, {"id": "master-2", "seat": SECOND})]
    assert runtime.masters == []
    assert [row["reason"] for row in master_refusals.read(store, SLUG, "master-2")] == [action]


@pytest.mark.feature("master-fill-launch-detached")
def test_a_failed_master_child_keeps_the_seat_alarm_and_drops_its_record(store: RedisStore) -> None:
    from scripts.swarm_v2 import master_seat_alarm

    MasterSeats(store.redis).set_count(SLUG, 2)
    action = master_fill.launch(
        SLUG, store.config(SLUG), store, FakeRuntime(fail=True), "master-2", {"owns": [], "masters": 2}, 5
    )
    assert action == f"master spawn failed in seat {SECOND}: herdr down"
    assert [a for a in store.agents(SLUG) if a.seat == SECOND] == []
    assert store.redis.hget(store.key(SLUG, master_seat_alarm.KEY), "master-2")


@pytest.mark.feature("master-fill-launch-detached")
def test_a_starting_master_whose_launch_is_in_flight_is_not_retired_as_stuck(
    store: RedisStore, calls: list[tuple[list[str], dict[str, Any]]]
) -> None:
    store.put_agent(SLUG, AgentRecord("sw-master-2", MASTER, "master-2", seat=SECOND, state="starting", started_at=1))
    _start(store, MASTER, "master-2", {"owns": [], "masters": 2})
    runtime = SimpleNamespace(live_names=set, retire=lambda agent, homes=(): True)
    late = 1 + 60 * 60 * 1000
    assert master_fill.retire_stuck(SLUG, store, runtime, late) == []
    assert [a.name for a in store.agents(SLUG)] == ["sw-master-2"]
    store.redis.delete(seat_launch.key(store, SLUG, SECOND))
    assert master_fill.retire_stuck(SLUG, store, runtime, late) == [
        f"retired stuck master sw-master-2 in seat {SECOND}"
    ]


@pytest.mark.feature("slave-seat-launch-detached")
def test_the_process_entry_uses_its_swarm_seat_and_token(store: RedisStore, monkeypatch: pytest.MonkeyPatch) -> None:
    ran: list[tuple[Any, ...]] = []
    monkeypatch.setattr(seat_launch, "connect", lambda: store)
    monkeypatch.setattr(seat_launch, "run", lambda *args: ran.append(args))
    assert seat_launch.main([SLUG, SLAVE_SEAT, "token"]) == 0
    assert ran == [(store, SLUG, SLAVE_SEAT, "token")]


@pytest.mark.feature("master-fill-launch-detached")
@pytest.mark.parametrize(("name", "feature"), [("slave-seats", SLAVE_FEATURE), ("master scale", MASTER_FEATURE)])
def test_both_seat_steps_stay_kept_and_placing_with_their_own_feature(name: str, feature: str) -> None:
    import_module("scripts.tick.steps.masters")
    found = {step.name: step for step in registry.steps()}[name]
    assert (found.feature, found.kept, found.placing) == (feature, True, True)  # pyright: ignore[reportAttributeAccessIssue]
