import json
from typing import Any

import pytest

from scripts.events.redis_state import RedisStateStore
from scripts.inbox.store import InboxStore
from scripts.scheduler.core import Scheduler
from scripts.scheduler.slots import InboxSlot
from tests.store_double import StoreDouble

pytestmark = pytest.mark.unit


@pytest.fixture
def redis() -> StoreDouble:
    return StoreDouble()


@pytest.fixture
def scheduler(redis: StoreDouble) -> Scheduler:
    return Scheduler(RedisStateStore(redis, "scheduler"), machine="proof")


@pytest.mark.parametrize("kind", ["timer", "cron"])
@pytest.mark.feature("scheduler-finished-rows")
def test_cancellation_between_claim_and_delivery_stays_cancelled(
    scheduler: Scheduler, redis: StoreDouble, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    if kind == "timer":
        entry = scheduler.timer(owner="operator", payload="cancelled", delay=1, now=100)
    else:
        entry = scheduler.cron(owner="operator", payload="cancelled", expression="* * * * *", now=100)
    entry.timeout.connect(InboxSlot("stale-proof"))
    entry.start(now=100)
    due = entry.record["due"]
    document = scheduler.document
    cancelled = False

    def cancel_after_snapshot() -> dict[str, Any]:
        nonlocal cancelled
        snapshot = document()
        if not cancelled and snapshot["entries"][entry.id]["state"] == "pending":
            cancelled = True
            entry.cancel()
        return snapshot

    monkeypatch.setattr(scheduler, "document", cancel_after_snapshot)
    assert scheduler.run_due(now=due) == 1
    assert cancelled
    assert entry.state == "cancelled"
    assert scheduler.run_due(now=due + 1) == 0
    assert InboxStore(redis).pending_items("stale-proof") == []


@pytest.mark.feature("scheduler-finished-rows")
def test_cancellation_during_a_stale_write_retry_stays_cancelled(
    scheduler: Scheduler, monkeypatch: pytest.MonkeyPatch
) -> None:
    entry = scheduler.timer(owner="operator", payload="cancelled", delay=1, now=100)
    scheduler.update(entry.id, lambda row: row.update(state="pending"))
    update = scheduler.state.update
    cancelled = False

    def cancel_before_commit(key: str, value: bytes, revision: Any) -> Any:
        nonlocal cancelled
        snapshot = json.loads(value)
        if not cancelled and snapshot["entries"][entry.id]["state"] == "stale":
            cancelled = True
            entry.cancel()
        return update(key, value, revision)

    monkeypatch.setattr(scheduler.state, "update", cancel_before_commit)
    assert scheduler.run_due(now=101) == 0
    assert cancelled
    assert entry.state == "cancelled"
    assert scheduler.run_due(now=102) == 0


@pytest.mark.parametrize("operation", ["idle", "insert"])
@pytest.mark.parametrize("owner", ["process", "agentihooks-gc", "agentihooks-reinstall", "login-check"])
@pytest.mark.feature("scheduler-finished-rows")
def test_stale_records_retire_at_the_one_hour_boundary(scheduler: Scheduler, operation: str, owner: str) -> None:
    entry = scheduler.timer(owner=owner, payload="stale history", at=100, now=0)
    scheduler.update(entry.id, lambda row: row.update(state="stale"))

    def sweep(now: float) -> None:
        if operation == "idle":
            assert scheduler.run_due(now=now) == 0
        else:
            scheduler.timer(owner="operator", payload="next", delay=1, now=now)

    sweep(3699)
    assert entry.state == "stale"
    sweep(3700)
    assert entry.id not in {row["id"] for row in scheduler.records()}


@pytest.mark.feature("scheduler-finished-rows")
def test_old_due_timer_and_cron_deliver_once_during_retirement(scheduler: Scheduler, redis: StoreDouble) -> None:
    timer = scheduler.timer(owner="operator", payload="timer", delay=1, now=0)
    cron = scheduler.cron(owner="operator", payload="cron", expression="* * * * *", now=0)
    for entry in (timer, cron):
        entry.timeout.connect(InboxSlot("stale-proof"))
        entry.start(now=0)
    assert scheduler.run_due(now=3700) == 2
    assert scheduler.run_due(now=3700) == 0
    assert sorted(item.text for item in InboxStore(redis).pending_items("stale-proof")) == [
        "cron",
        "timer",
    ]
    assert cron.state == "active"
    assert cron.record["due"] == 3720
