import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from scripts.events import memory
from scripts.events.config import BusConfig
from scripts.scheduler import service, slots
from scripts.scheduler.core import Scheduler
from tests.scheduler.deliveries import pending

pytestmark = pytest.mark.unit
STARTED: list[str] = []


@pytest.fixture
def state():
    bus = memory.open_bus(BusConfig())
    yield bus.state("scheduler")
    bus.close()


def test_interleaved_deliveries_keep_their_history(state):
    one, other = pending(state, "one"), pending(state, "other")
    assert slots.first_delivery(state, *one) is True
    assert slots.first_delivery(state, *other) is True
    assert slots.first_delivery(state, *one) is False


def test_distinct_concurrent_deliveries_are_not_acknowledged_without_delivery(state, monkeypatch):
    deliveries = [pending(state, "one"), pending(state, "other")]
    barrier = Barrier(2)
    update = state.update
    together = iter([True, True])

    def raced(key, value, revision):
        if next(together, False):
            barrier.wait(timeout=5)
        return update(key, value, revision)

    monkeypatch.setattr(state, "update", raced)
    with ThreadPoolExecutor(2) as workers:
        results = list(workers.map(lambda delivery: slots.first_delivery(state, *delivery), deliveries))
    assert results == [True, True]


def test_a_mark_an_earlier_release_kept_still_counts(state):
    import hashlib

    event, delivery = pending(state, "one")
    earlier = hashlib.sha256(json.dumps(["owner", delivery]).encode()).hexdigest()
    state.create(f"delivered.{earlier}", delivery.encode())
    assert slots.first_delivery(state, event, delivery) is False


def started_once(event, delivery_id, state):
    if slots.first_delivery(state, event, delivery_id):
        STARTED.append(event["payload"])


@pytest.mark.feature("delivery-mark-ends-with-its-delivery")
def test_a_delivery_mark_lasts_until_the_write_that_ends_its_delivery(state, monkeypatch):
    STARTED.clear()
    scheduler = Scheduler(state, machine="proof")
    entry = scheduler.interval(owner="owner", payload="sweep", every=60, now=0)
    entry.timeout.connect(started_once)
    entry.start(now=0)
    with monkeypatch.context() as broken:
        broken.setattr(Scheduler, "update", Mock(side_effect=ConnectionError("lost")))
        with pytest.raises(ConnectionError, match="lost"):
            scheduler.run_due(now=60)
    assert STARTED == ["sweep"]
    assert len(entry.record["pending"]["started"]) == 1

    scheduler.run_due(now=61)
    assert STARTED == ["sweep"]
    assert entry.state == "active" and "pending" not in entry.record

    scheduler.run_due(now=180)
    assert STARTED == ["sweep", "sweep"]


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
