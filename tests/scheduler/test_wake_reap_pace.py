from __future__ import annotations

import json
from typing import TYPE_CHECKING
from unittest.mock import Mock

import pytest

from scripts.events.redis_state import RedisStateStore
from scripts.scheduler import lease
from scripts.scheduler.core import Scheduler
from scripts.scheduler.lease import Lease
from scripts.scheduler.wake_reap import WakeReaper

if TYPE_CHECKING:
    import fakeredis

pytestmark = pytest.mark.unit

DRAIN = 30


@pytest.fixture
def scheduler(monkeypatch: pytest.MonkeyPatch) -> tuple[Scheduler, fakeredis.FakeRedis]:
    import fakeredis

    monkeypatch.setenv("AGENTIHOOKS_DEPLOYMENT", "cloud")
    monkeypatch.setenv("AGENTIHOOKS_HIVE_ID", "member")
    monkeypatch.setattr(lease, "Thread", Mock())
    redis = fakeredis.FakeRedis(decode_responses=True)
    return Scheduler(RedisStateStore(redis, "scheduler-member"), machine="automation"), redis


def _orphans(owner: Scheduler, redis: fakeredis.FakeRedis, count: int) -> list[str]:
    keys = [owner.key(f"wake:{number}") for number in range(count)]
    for key in keys:
        redis.rpush(key, "wake")
    return keys


@pytest.mark.feature("scheduler-wake-reap-drain-pace")
def test_two_passes_inside_the_drain_interval_delete_only_one_batch(
    scheduler: tuple[Scheduler, fakeredis.FakeRedis], monkeypatch: pytest.MonkeyPatch
) -> None:
    owner, redis = scheduler
    state = owner.state
    assert isinstance(state, RedisStateStore)
    keys = _orphans(owner, redis, 1001)
    monkeypatch.setattr(redis, "scan", Mock(return_value=(0, keys)))
    reaper = WakeReaper(state, owner.name("entries"), owner.key("wake:"))
    reaper.run(100)
    assert sum(redis.exists(key) for key in keys) == 1
    reaper.run(101)
    reaper.run(100 + DRAIN - 1)
    assert sum(redis.exists(key) for key in keys) == 1
    reaper.run(100 + DRAIN)
    assert sum(redis.exists(key) for key in keys) == 0


@pytest.mark.feature("scheduler-wake-reap-drain-pace")
def test_a_backlog_waits_the_drain_interval_between_scheduler_passes(
    scheduler: tuple[Scheduler, fakeredis.FakeRedis],
) -> None:
    owner, redis = scheduler
    keys = _orphans(owner, redis, 1001)
    assert owner.run_due(now=0) == 0
    left = sum(redis.exists(key) for key in keys)
    assert 0 < left < len(keys)
    for now in range(1, DRAIN):
        assert owner.run_due(now=now) == 0
        assert sum(redis.exists(key) for key in keys) == left
    assert owner.run_due(now=DRAIN) == 0
    assert sum(redis.exists(key) for key in keys) == 0


@pytest.mark.feature("scheduler-wake-reap-drain-pace")
def test_a_pass_with_due_work_fires_its_timer_without_running_a_wake_batch(
    scheduler: tuple[Scheduler, fakeredis.FakeRedis], monkeypatch: pytest.MonkeyPatch
) -> None:
    owner, redis = scheduler
    orphan = owner.key("wake:orphan")
    redis.rpush(orphan, "wake")
    held = list[Lease | None]()
    run = WakeReaper.run

    def recording(reaper: WakeReaper, now: float, lease_held: Lease | None = None) -> None:
        held.append(lease_held)
        run(reaper, now, lease_held)

    monkeypatch.setattr(WakeReaper, "run", recording)
    timer = owner.timer(owner="operator", payload=json.dumps({"key": "x"}), delay=0, now=0)
    timer.start(now=0)
    assert owner.run_due(now=0) == 1
    assert held == []
    assert redis.lrange(orphan, 0, -1) == ["wake"]
    assert owner.run_due(now=1) == 0
    assert held == [None]
    assert redis.exists(orphan) == 0
