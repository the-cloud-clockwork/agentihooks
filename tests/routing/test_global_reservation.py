from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from scripts.routing import reservation


@pytest.fixture
def clock(monkeypatch):
    now = [100.0]
    monkeypatch.setattr("time.time", lambda: now[0])
    return now


@pytest.fixture
def redis(clock):
    import fakeredis

    return fakeredis.FakeRedis(decode_responses=True)


def test_concurrent_reservations_at_cap_one_have_one_winner(redis):
    slots = reservation.LaunchSlots(redis)
    ready = Barrier(2)

    def take(execution):
        ready.wait()
        return slots.reserve("claude:one", execution, 1, 1000)

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(take, ["first", "second"]))
    assert sorted(results) == [False, True]
    assert slots.counts() == {"claude:one": 1}


def test_reservation_reading_retains_the_atomic_refusal_count(redis):
    slots = reservation.LaunchSlots(redis)
    assert slots.reserve_reading("claude:one", "first", 2, 1000) == reservation.SlotReading(True, 0)
    assert slots.reserve("claude:one", "second", 2, 1000) is True
    refused = slots.reserve_reading("claude:one", "third", 2, 1000)
    assert slots.release("first") is True
    assert refused == reservation.SlotReading(False, 2)
    assert slots.counts() == {"claude:one": 1}
    assert slots.reserve("claude:one", "third", 2, 1000) is True


def test_expiry_and_exit_release_capacity(redis, clock):
    slots = reservation.LaunchSlots(redis)
    assert slots.reserve("claude:one", "first", 1, 1000)
    assert slots.reserve("claude:one", "first", 1, 1000)
    assert not slots.reserve("claude:one", "second", 1, 1000)
    clock[0] += 1.001
    assert slots.counts() == {}
    assert slots.reserve("claude:one", "second", 1, 1000)
    assert slots.release("second")
    assert not slots.release("second")
    assert slots.counts() == {}
    assert slots.reserve("claude:one", "third", 1, 1000)


def test_a_live_hive_keeps_its_session_report_counted_until_its_heartbeat_goes_stale(redis, clock):
    import json

    from scripts.hive import registry

    redis.sadd(registry.INDEX, "h1")
    redis.hset(registry.key("h1"), "heartbeat_at", int(clock[0] * 1000))
    redis.set(f"{registry.key('h1')}:sessions", json.dumps({"codex:one": 6}), ex=45)
    slots = reservation.LaunchSlots(redis)
    for _ in range(6):
        clock[0] += 10
        registry.touch(redis, "h1", int(clock[0] * 1000))
    assert slots.reserve_reading("codex:one", "late", 6, 1000) == reservation.SlotReading(False, 6)
    redis.expire(f"{registry.key('h1')}:sessions", 600)
    clock[0] += registry.LIVE_MS / 1000 + 1
    assert slots.reserve_reading("codex:one", "late", 6, 1000) == reservation.SlotReading(True, 0)


@pytest.mark.parametrize("cap,ttl", [(-1, 1), (True, 1), (1, 0), (1, 300001), (1, True), (1.0, 1), (1, 1.0)])
def test_invalid_launch_bounds_are_refused(redis, cap, ttl):
    with pytest.raises(ValueError, match="invalid launch slot cap or lifetime"):
        reservation.LaunchSlots(redis).reserve("claude:one", "first", cap, ttl)


def test_acknowledgement_and_heartbeat_refresh_are_bounded(redis, clock):
    slots = reservation.LaunchSlots(redis)
    assert not slots.acknowledge("missing")
    assert not slots.reserve("claude:one", "none", 0, 1000)
    assert slots.reserve("claude:one", "first", 1, 1)
    assert slots.acknowledge("first")
    assert slots.acknowledge("first")
    clock[0] += 44
    slots.refresh(["first", "missing"])
    clock[0] += 1
    assert slots.counts() == {"claude:one": 1}
    assert slots.counts({"first"}) == {}
    clock[0] += 44.0005
    assert slots.counts() == {}
    assert not slots.release("first")
    assert not slots.acknowledge("first")


def test_pending_refresh_and_cross_account_retry_do_not_take_new_room(redis, clock):
    slots = reservation.LaunchSlots(redis)
    assert slots.reserve("claude:one", "first", 1, 1000)
    assert not slots.reserve("codex:one", "first", 1, 1000)
    slots.refresh(["first"])
    clock[0] += 1.0005
    assert slots.counts() == {}
    assert slots.reserve("codex:one", "second", 1, 300000)
    assert slots.reserve("claude:one", "third", 1, 1000)
    assert slots.counts() == {"codex:one": 1, "claude:one": 1}


@pytest.mark.feature("worker-master-slot-gate")
def test_slot_gate_reads_the_master_census(monkeypatch: pytest.MonkeyPatch) -> None:
    from unittest.mock import Mock

    from scripts.routing import aggregate
    from scripts.routing.master_account import MasterAccount

    environ = {"AGENTIHOOKS_RUNTIME_BACKEND": "kubernetes"}
    monkeypatch.setattr(reservation.master_account, "load_logins", lambda env: (MasterAccount("codex", "one"),))
    census = Mock(return_value={"codex:one": {"masters": 1}})
    monkeypatch.setattr(aggregate, "current", census)
    gate = reservation.slot_gate("codex", environ)
    assert gate.accounts == frozenset({"one"})
    assert gate.closes("one", 70.0)
    assert not gate.closes("one", 70.1)
    census.assert_called()


@pytest.mark.feature("worker-master-slot-gate")
def test_slot_gate_closes_nothing_the_master_census_shows_idle(monkeypatch: pytest.MonkeyPatch) -> None:
    from unittest.mock import Mock

    from scripts.routing import aggregate
    from scripts.routing.master_account import MasterAccount

    environ = {"AGENTIHOOKS_RUNTIME_BACKEND": "kubernetes"}
    monkeypatch.setattr(reservation.master_account, "load_logins", lambda env: (MasterAccount("codex", "one"),))
    monkeypatch.setattr(aggregate, "current", Mock(return_value={"codex:one": {"masters": 0}}))
    gate = reservation.slot_gate("codex", environ)
    assert gate.accounts == frozenset()
    assert not gate.closes("one", 70.0)
