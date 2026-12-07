import json
from collections.abc import Iterator
from typing import Any
from unittest.mock import Mock

import fakeredis
import pytest

from scripts.events.redis_state import RedisStateStore
from scripts.scheduler.core import Scheduler

pytestmark = pytest.mark.unit


@pytest.fixture
def scheduler(monkeypatch: pytest.MonkeyPatch) -> tuple[Scheduler, fakeredis.FakeRedis]:
    monkeypatch.setenv("AGENTIHOOKS_DEPLOYMENT", "cloud")
    monkeypatch.setenv("AGENTIHOOKS_HIVE_ID", "member")
    redis = fakeredis.FakeRedis(decode_responses=True)
    return Scheduler(RedisStateStore(redis, "scheduler-member"), machine="automation"), redis


@pytest.mark.feature("scheduler-orphan-wake-reap")
def test_reap_drains_only_persistent_orphan_lists_in_own_namespace(
    scheduler: tuple[Scheduler, fakeredis.FakeRedis], monkeypatch: pytest.MonkeyPatch
) -> None:
    owner, redis = scheduler
    prefix = owner.key("wake:")
    orphans = {f"{prefix}{number}" for number in range(1001)}
    live = owner.timer(owner="process", payload=json.dumps({"key": prefix + "live"}), delay=10000, now=0)
    live.start(now=0)
    expiring = prefix + "expiring"
    foreign = Scheduler(owner.state, machine="other").key("wake:foreign")
    string = prefix + "string"
    for key in [*orphans, prefix + "live", expiring, foreign]:
        redis.rpush(key, "wake")
    redis.expire(expiring, 3600)
    redis.set(string, "keep")
    scan = redis.scan_iter

    def candidates(**kwargs: Any) -> Iterator[Any]:
        yield from scan(**kwargs)
        yield foreign
        yield prefix + "missing"

    monkeypatch.setattr(redis, "scan_iter", candidates)
    unlink = Mock(wraps=redis.unlink)
    monkeypatch.setattr(redis, "unlink", unlink)
    owner.timer(owner="operator", payload="dispatch", delay=0, now=0).start(now=0)
    for now in range(3):
        before = unlink.call_count
        owner.run_due(now=now)
        assert unlink.call_count - before <= 1000
    assert {call.args[0] for call in unlink.call_args_list} == orphans
    assert redis.lrange(prefix + "live", 0, -1) == ["wake"]
    assert redis.lrange(expiring, 0, -1) == ["wake"]
    assert redis.lrange(foreign, 0, -1) == ["wake"]
    assert redis.get(string) == "keep"
    assert owner.get(live.id).state == "active"


@pytest.mark.feature("scheduler-orphan-wake-reap")
def test_idle_scheduler_reaps_hourly_without_dispatch_work(scheduler: tuple[Scheduler, fakeredis.FakeRedis]) -> None:
    owner, redis = scheduler
    key = owner.key("wake:old")
    redis.rpush(key, "wake")
    assert owner.run_due(now=100) == 0
    assert redis.exists(key) == 0
    redis.rpush(key, "next")
    assert owner.run_due(now=3699) == 0
    assert redis.lrange(key, 0, -1) == ["next"]
    assert owner.run_due(now=3700) == 0
    assert redis.exists(key) == 0


@pytest.mark.feature("scheduler-orphan-wake-reap")
def test_a_wake_list_gaining_expiry_before_unlink_survives(
    scheduler: tuple[Scheduler, fakeredis.FakeRedis], monkeypatch: pytest.MonkeyPatch
) -> None:
    owner, redis = scheduler
    key = owner.key("wake:racing")
    redis.rpush(key, "wake")
    ttl = redis.ttl
    reads = 0

    def gaining_expiry(candidate: str) -> int:
        nonlocal reads
        if candidate == key:
            reads += 1
            if reads == 2:
                redis.expire(key, 3600)
        return ttl(candidate)

    monkeypatch.setattr(redis, "ttl", gaining_expiry)
    owner.run_due(now=100)
    assert reads == 2
    assert redis.lrange(key, 0, -1) == ["wake"]
    assert redis.ttl(key) > 0
