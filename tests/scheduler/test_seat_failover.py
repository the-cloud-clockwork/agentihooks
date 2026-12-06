import asyncio
from collections.abc import Coroutine
from pathlib import Path
from typing import Any

import fakeredis
import pytest

from scripts.events.redis_state import RedisStateStore
from scripts.inbox.seats import SeatRegistry
from scripts.inbox.store import InboxStore
from scripts.scheduler import service
from scripts.scheduler.core import Scheduler
from scripts.scheduler.slots import InboxSlot

pytestmark = [pytest.mark.unit, pytest.mark.feature("scheduler-seat-failover")]


@pytest.mark.asyncio
@pytest.mark.feature("scheduler-seat-failover")
async def test_surviving_host_dispatches_a_workstation_seat_cron_without_recreating_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    redis = fakeredis.FakeRedis(decode_responses=True)
    source = Scheduler(RedisStateStore(redis, "scheduler"), machine="workstation")
    survivor = Scheduler(RedisStateStore(redis, "scheduler-hive-one"), machine="hive-one")
    address = "master@failover-proof"
    occupant = "master@123456-2"
    SeatRegistry(redis).occupy(address, occupant, at=1)
    cron = source.cron(owner="operator", payload="retained manual duty", expression="* * * * *", now=0)
    cron.timeout.connect(InboxSlot(address))
    cron.start(now=0)
    before = cron.record
    stop = asyncio.Event()

    async def end_pass(awaitable: Coroutine[Any, Any, bool], timeout: float) -> bool:
        awaitable.close()
        stop.set()
        return True

    monkeypatch.setattr(service, "runtime_dir", lambda *_args: tmp_path)
    monkeypatch.setattr(service.asyncio, "wait_for", end_pass)
    monkeypatch.setattr(Scheduler, "collect_runs", lambda _self: 0)
    monkeypatch.setattr("scripts.scheduler.core.time.time", lambda: 180.0)
    await service.run(survivor, stop)

    items = InboxStore(redis).pending_items(occupant)
    assert [item.text for item in items] == ["retained manual duty"]
    after = source.get(cron.id).record
    assert after["due"] == 240
    for field in ("id", "owner", "payload", "expression", "timezone", "slots", "started_at"):
        assert after[field] == before[field]
    assert survivor.records() == []
