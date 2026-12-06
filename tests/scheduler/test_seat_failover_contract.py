import asyncio
from collections.abc import Callable
from pathlib import Path
from typing import Any

import fakeredis
import pytest

from scripts.events.redis_state import RedisStateStore
from scripts.inbox.seats import SeatRegistry
from scripts.inbox.store import InboxStore
from scripts.scheduler import service
from scripts.scheduler.core import Entry, Scheduler
from scripts.scheduler.lease import Lease, dispatch_lock
from scripts.scheduler.seats import SeatDispatch
from scripts.scheduler.slots import CallableSlot, InboxSlot
from tests.scheduler import leases

pytestmark = pytest.mark.unit
ADDRESS = "master@failover-proof"
OCCUPANT = "master@123456-2"


@pytest.fixture
def redis() -> fakeredis.FakeRedis:
    result = fakeredis.FakeRedis(decode_responses=True)
    SeatRegistry(result).occupy(ADDRESS, OCCUPANT, at=1)
    return result


def host(redis: fakeredis.FakeRedis, machine: str) -> Scheduler:
    return Scheduler(RedisStateStore(redis, f"scheduler-{machine}"), machine=machine)


def seat_timer(on: Scheduler) -> Entry:
    entry = on.timer(owner="operator", payload="once", delay=1, now=100)
    entry.timeout.connect(InboxSlot(ADDRESS))
    entry.start(now=100)
    return entry


@pytest.mark.feature("scheduler-seat-failover")
def test_every_inventoried_cron_retains_its_intent_and_routes_to_the_new_occupant(
    redis: fakeredis.FakeRedis,
) -> None:
    source = host(redis, "workstation")
    inventory = [
        ("master loop", "3,23,53 * * * *"),
        ("priorities sweep", "21,51 * * * *"),
        ("resource check", "27,57 * * * *"),
        ("stall drive", "5,35 * * * *"),
        ("progress sheet", "11,41 * * * *"),
        ("progress email", "13,43 * * * *"),
        ("safety nudge", "17 * * * *"),
        ("fan reminder", "17 * * * *"),
        ("lab unfreeze", "10 0 2 12 *"),
        ("standalone relay", "*/20 * * * *"),
        ("hive document sweep", "21,51 * * * *"),
    ]
    now = 1796535600
    before = {}
    for label, expression in inventory:
        entry = source.cron(owner="operator", payload=label, expression=expression, now=now)
        entry.timeout.connect(InboxSlot(ADDRESS))
        entry.start(now=now)
        before[label] = entry.record
    successor = "master@123456-3"
    SeatRegistry(redis).occupy(ADDRESS, successor, at=2)
    survivor = host(redis, "hive-one")
    assert SeatDispatch(survivor.state).run_due(now=now + 3600) == 10
    inbox = InboxStore(redis)
    items = inbox.pending_mail(successor)
    assert {item.text for item in items} == {label for label, _ in inventory if label != "lab unfreeze"}
    assert not inbox.acts_for(OCCUPANT, ADDRESS)
    for item in items:
        assert inbox.deliver(item.id, OCCUPANT) is None
        assert inbox.deliver(item.id, successor) is not None
    for label, record in before.items():
        current = source.get(record["id"]).record
        if label == "lab unfreeze":
            assert current == record
            assert current["due"] == 1827706200
        else:
            assert current["due"] > now + 3600
            for field in ("id", "owner", "payload", "expression", "timezone", "slots", "started_at"):
                assert current[field] == record[field]
    assert SeatDispatch(host(redis, "hive-two").state).run_due(now=now + 3600) == 0
    assert inbox.pending_mail(successor) == []
    assert survivor.records() == []
    future = before["lab unfreeze"]["due"]
    assert SeatDispatch(host(redis, "hive-three").state).run_due(now=future) == 11
    lab = [item for item in inbox.pending_mail(successor) if item.text == "lab unfreeze"]
    assert len(lab) == 1
    assert SeatDispatch(host(redis, "hive-four").state).run_due(now=future) == 0
    assert [item.id for item in inbox.pending_mail(successor) if item.text == "lab unfreeze"] == [lab[0].id]


@pytest.mark.feature("scheduler-seat-failover")
def test_contending_hosts_share_the_source_fence_and_keep_both_host_gc_callbacks_local(
    monkeypatch: pytest.MonkeyPatch, redis: fakeredis.FakeRedis
) -> None:
    source, survivor = host(redis, "workstation"), host(redis, "hive-one")
    entry = seat_timer(source)
    callbacks = []
    monkeypatch.setattr(CallableSlot, "deliver", lambda _self, event, *_args: callbacks.append(event["payload"]))
    for on, payload in ((source, "workstation gc"), (survivor, "hive gc")):
        gc = on.timer(owner="agentihooks-gc", payload=payload, delay=1, now=100)
        gc.timeout.connect(CallableSlot("hooks.lifecycle.timer:sweep"))
        gc.start(now=100)
    before = entry.record
    with dispatch_lock(source.state, source.name("entries")):
        assert SeatDispatch(survivor.state).run_due(now=110) == 0
        assert entry.record == before
    assert SeatDispatch(survivor.state).run_due(now=110) == 1
    assert callbacks == []
    assert len(InboxStore(redis).pending_mail(OCCUPANT)) == 1
    assert source.run_due(now=110) == 1
    assert survivor.run_due(now=110) == 1
    assert callbacks == ["workstation gc", "hive gc"]


@pytest.mark.feature("scheduler-seat-failover")
def test_successor_replays_the_same_inbox_receipt_after_delivery_acceptance_and_owner_loss(
    monkeypatch: pytest.MonkeyPatch, redis: fakeredis.FakeRedis
) -> None:
    source = host(redis, "workstation")
    entry = seat_timer(source)
    deliver = InboxSlot.deliver

    def lose_owner(self: InboxSlot, event: dict[str, Any], receipt: str, state: RedisStateStore) -> None:
        deliver(self, event, receipt, state)
        leases.steal(source)

    with monkeypatch.context() as fault:
        fault.setattr(InboxSlot, "deliver", lose_owner)
        assert SeatDispatch(host(redis, "hive-one").state).run_due(now=101) == 0
    assert entry.state == "pending"
    pending = entry.record["pending"]
    assert pending["scheduled_at"] == 101
    assert pending["delivered"] == []
    inbox = InboxStore(redis)
    accepted = inbox.pending_mail(OCCUPANT)
    assert len(accepted) == 1
    leases.free(source)
    assert SeatDispatch(host(redis, "hive-two").state).run_due(now=110) == 0
    assert entry.state == "fired"
    assert [item.id for item in inbox.pending_mail(OCCUPANT)] == [accepted[0].id]


@pytest.mark.feature("scheduler-seat-failover")
def test_successor_keeps_acknowledged_slots_when_the_old_owner_cannot_finish(
    monkeypatch: pytest.MonkeyPatch, redis: fakeredis.FakeRedis
) -> None:
    source = host(redis, "workstation")
    entry = seat_timer(source)
    update = Scheduler.update

    def lose_after_ack(
        self: Scheduler, entry_id: str, change: Callable[[dict[str, Any]], None], *, lease: Lease | None = None
    ) -> None:
        update(self, entry_id, change, lease=lease)
        if lease is not None:
            leases.steal(source)

    with monkeypatch.context() as fault:
        fault.setattr(Scheduler, "update", lose_after_ack)
        assert SeatDispatch(host(redis, "hive-one").state).run_due(now=101) == 0
    assert entry.state == "pending"
    assert len(entry.record["pending"]["delivered"]) == 1
    leases.free(source)
    monkeypatch.setattr(InboxSlot, "deliver", lambda *_args: pytest.fail("acknowledged slot replayed"))
    assert SeatDispatch(host(redis, "hive-two").state).run_due(now=110) == 0
    assert entry.state == "fired"
    assert len(InboxStore(redis).pending_mail(OCCUPANT)) == 1


@pytest.mark.asyncio
@pytest.mark.feature("scheduler-seat-failover")
async def test_a_drained_runner_starts_no_shared_occurrence_and_a_survivor_resumes_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, redis: fakeredis.FakeRedis
) -> None:
    source, survivor = host(redis, "workstation"), host(redis, "hive-one")
    entry = seat_timer(source)
    stop = asyncio.Event()
    monkeypatch.setattr(service, "runtime_dir", lambda *_args: tmp_path)
    monkeypatch.setattr(survivor, "collect_runs", lambda: stop.set())
    await service.run(survivor, stop)
    assert entry.state == "active"
    assert InboxStore(redis).pending_mail(OCCUPANT) == []
    assert SeatDispatch(host(redis, "hive-two").state).run_due(now=110) == 1
    assert entry.state == "fired"
    await service.run(survivor, stop)
    assert len(InboxStore(redis).pending_mail(OCCUPANT)) == 1


@pytest.mark.feature("scheduler-seat-failover")
def test_a_survivor_neither_claims_nor_reaps_an_abandoned_workstation_process_timer(
    redis: fakeredis.FakeRedis,
) -> None:
    source = host(redis, "workstation")
    entry = seat_timer(source)
    orphan = source.timer(owner="process", payload="old process timer", delay=1, now=0)
    before = orphan.record
    assert SeatDispatch(host(redis, "hive-one").state).run_due(now=10000) == 1
    assert entry.state == "fired"
    assert source.get(orphan.id).record == before
    assert len(InboxStore(redis).pending_mail(OCCUPANT)) == 1
