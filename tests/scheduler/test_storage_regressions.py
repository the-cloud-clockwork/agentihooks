import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.events import memory
from scripts.events.config import BusConfig
from scripts.scheduler import service, slots
from scripts.scheduler.core import Scheduler
from scripts.scheduler.lease import dispatch_lock

pytestmark = pytest.mark.unit
STARTED: list[str] = []


@pytest.fixture
def state():
    bus = memory.open_bus(BusConfig())
    yield bus.state("scheduler")
    bus.close()


def test_interleaved_deliveries_keep_their_history(state):
    assert slots.first_delivery(state, "owner", "A") is True
    assert slots.first_delivery(state, "owner", "B") is True
    assert slots.first_delivery(state, "owner", "A") is False
    assert slots.first_delivery(state, "other", "A") is True


def test_distinct_concurrent_deliveries_are_not_acknowledged_without_delivery(state, monkeypatch):
    barrier = Barrier(2)
    create = state.create

    def together(key, value):
        barrier.wait(timeout=5)
        return create(key, value)

    monkeypatch.setattr(state, "create", together)
    with ThreadPoolExecutor(2) as workers:
        results = list(workers.map(lambda delivery: slots.first_delivery(state, "owner", delivery), ["A", "B"]))
    assert results == [True, True]


def test_a_delivery_is_kept_under_its_hashed_owner_and_id(state):
    import hashlib

    assert slots.first_delivery(state, "owner", "A") is True
    key = "delivered." + hashlib.sha256(json.dumps(["owner", "A"]).encode()).hexdigest()
    assert state.get(key).value == b"A"


def test_a_delivery_key_holding_another_id_is_refused(state):
    import hashlib

    from scripts.events.bus import StateConflict

    key = "delivered." + hashlib.sha256(json.dumps(["owner", "A"]).encode()).hexdigest()
    state.create(key, b"B")
    with pytest.raises(StateConflict):
        slots.first_delivery(state, "owner", "A")


def record_start(event, delivery_id, state):
    STARTED.append(event["payload"])


@pytest.mark.feature("delivery-mark-in-the-pending-row-counts")
def test_a_mark_in_the_pending_row_keeps_a_delivery_from_running_again(state):
    STARTED.clear()
    scheduler = Scheduler(state, machine="proof")
    entry = scheduler.interval(owner="owner", payload="sweep", every=60, now=0)
    entry.timeout.connect(record_start)
    entry.start(now=0)
    scheduler.change(lambda document: Scheduler._claim(document, 60))
    pending = entry.record["pending"]
    started = [f"{pending['id']}:{pending['slots'][0]['id']}"]
    scheduler.update(entry.id, lambda current: current["pending"].update(started=started))

    scheduler.run_due(now=61)
    assert STARTED == []
    assert entry.state == "active" and "pending" not in entry.record

    scheduler.run_due(now=180)
    assert STARTED == ["sweep"]


def start_once(event: dict[str, Any], delivery_id: str, state: Any) -> None:
    if slots.first_delivery(state, event["owner"], delivery_id):
        STARTED.append(delivery_id)
        raise RuntimeError("ended before its delivery was acknowledged")


def own_key(delivery_id: str) -> str:
    return "delivered." + hashlib.sha256(json.dumps(["owner", delivery_id]).encode()).hexdigest()


@pytest.mark.feature("delivery-mark-in-the-pending-row-counts")
def test_a_scheduled_delivery_keeps_its_mark_in_the_pending_row_alone(state: Any) -> None:
    STARTED.clear()
    scheduler = Scheduler(state, machine="proof")
    entry = scheduler.interval(owner="owner", payload="sweep", every=60, now=0)
    entry.timeout.connect(start_once)
    entry.start(now=0)

    scheduler.run_due(now=60)
    [delivery_id] = STARTED
    assert entry.record["pending"]["started"] == [delivery_id]
    assert state.get(own_key(delivery_id)) is None

    scheduler.run_due(now=61)
    assert STARTED == [delivery_id]
    assert entry.state == "active" and "pending" not in entry.record

    scheduler.run_due(now=180)
    assert len(set(STARTED)) == 2


@pytest.mark.feature("delivery-mark-in-the-pending-row-counts")
def test_a_mark_an_older_release_left_under_its_own_key_still_counts(state: Any) -> None:
    STARTED.clear()
    scheduler = Scheduler(state, machine="proof")
    entry = scheduler.interval(owner="owner", payload="sweep", every=60, now=0)
    entry.timeout.connect(start_once)
    entry.start(now=0)
    scheduler.change(lambda document: Scheduler._claim(document, 60))
    pending = entry.record["pending"]
    delivery_id = f"{pending['id']}:{pending['slots'][0]['id']}"
    state.create(own_key(delivery_id), delivery_id.encode())

    scheduler.run_due(now=61)
    assert STARTED == []
    assert entry.state == "active" and "pending" not in entry.record


@pytest.mark.feature("delivery-mark-in-the-pending-row-counts")
def test_a_delivery_whose_schedule_moved_on_is_not_started(state: Any) -> None:
    scheduler = Scheduler(state, machine="proof")
    entry = scheduler.interval(owner="owner", payload="sweep", every=60, now=0)
    entry.timeout.connect(start_once)
    entry.start(now=0)
    scheduler.change(lambda document: Scheduler._claim(document, 60))
    pending_id = entry.record["pending"]["id"]
    with dispatch_lock(state, scheduler.name("entries")) as lease:
        assert scheduler._start(entry.id, "another", lease, "d") is False
        assert scheduler._start("gone", pending_id, lease, "d") is False
        assert scheduler._start(entry.id, pending_id, lease, "d") is True
        assert scheduler._start(entry.id, pending_id, lease, "d") is False
        entry.cancel()
        assert scheduler._start(entry.id, pending_id, lease, "e") is False


def test_legacy_schedules_preserve_pending_delivery_and_retirement(state, monkeypatch):
    import fakeredis

    from scripts.swarm import store

    redis = fakeredis.FakeRedis(decode_responses=True)
    monkeypatch.setenv("AGENTIHOOKS_STATE_BACKEND", "redis")
    monkeypatch.setattr(store, "redis_client", lambda: redis)
    old = Scheduler(state, machine="legacy")
    entry = old.timer(owner="owner", payload="payload", delay=2, now=10)
    entry.start(now=10)
    old.change(lambda document: old._claim(document, 12))
    record = entry.record
    redis.hset(old.key("entries"), entry.id, json.dumps(record))
    redis.hset(old.key("retired"), "retired", "1")
    migrated = Scheduler(machine="legacy")
    assert migrated.get(entry.id).record == record
    assert migrated.document()["retired"] == {"retired": True}
    migrated.update(entry.id, lambda current: current.__setitem__("payload", "changed"))
    assert Scheduler(machine="legacy").get(entry.id).record["payload"] == "changed"


def test_bus_only_scheduler_starts_its_supervisor(tmp_path, monkeypatch):
    monkeypatch.setattr(service, "runtime_dir", lambda *_args: tmp_path)
    monkeypatch.setattr(service, "installed", lambda: True)
    spawn = Mock()
    monkeypatch.setattr(service, "subprocess", SimpleNamespace(Popen=spawn, DEVNULL=service.subprocess.DEVNULL))
    env = {"AGENTIHOOKS_STATE_BACKEND": "bus", "AGENTIHOOKS_BUS": "nats", "AGENTIHOOKS_BUS_URL": "nats://one:4222"}
    assert service.ensure_running(env) is True
    assert spawn.call_args.kwargs["env"] == env


def test_bus_runtime_locks_separate_endpoints_and_redis():
    first = {"AGENTIHOOKS_STATE_BACKEND": "bus", "AGENTIHOOKS_BUS": "nats", "AGENTIHOOKS_BUS_URL": "nats://one:4222"}
    second = {**first, "AGENTIHOOKS_BUS_URL": "nats://two:4222"}
    assert len({service.runtime_dir(first), service.runtime_dir(second), service.runtime_dir({})}) == 3


def test_scoped_swarm_runtime_locks_are_distinct_but_unscoped_locks_are_shared():
    first = {"AGENTIHOOKS_STATE_BACKEND": "bus", "AGENTIHOOKS_BUS_SCOPED": "1", "AGENTIHOOKS_SWARM": "one"}
    second = {**first, "AGENTIHOOKS_SWARM": "two"}
    assert service.runtime_dir(first) != service.runtime_dir(second)
    first["AGENTIHOOKS_BUS_SCOPED"] = second["AGENTIHOOKS_BUS_SCOPED"] = "0"
    assert service.runtime_dir(first) == service.runtime_dir(second)
