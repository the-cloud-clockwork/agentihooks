from __future__ import annotations

import json
from collections.abc import Callable
from functools import partial
from typing import TYPE_CHECKING, Any
from unittest.mock import Mock

import pytest

from scripts.events.redis_state import RedisStateStore
from scripts.scheduler.core import Scheduler

if TYPE_CHECKING:
    import fakeredis

pytestmark = pytest.mark.unit


@pytest.fixture
def scheduler(monkeypatch: pytest.MonkeyPatch) -> tuple[Scheduler, fakeredis.FakeRedis]:
    import fakeredis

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
    scan = redis.scan

    def candidates(*args: Any, **kwargs: Any) -> tuple[int, list[Any]]:
        cursor, page = scan(*args, **kwargs)
        return cursor, [*page, foreign, prefix + "missing"]

    monkeypatch.setattr(redis, "scan", candidates)
    owner.timer(owner="operator", payload="dispatch", delay=0, now=0).start(now=0)
    planted = orphans | {prefix + "live", expiring, foreign, string}
    remaining = planted
    deleted = set[str]()
    for now in range(3):
        owner.run_due(now=now)
        after = {key for key in planted if redis.exists(key)}
        removed = remaining - after
        assert len(removed) <= 1000
        deleted.update(removed)
        remaining = after
    assert deleted == orphans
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
        result = ttl(candidate)
        if candidate == key:
            reads += 1
            redis.expire(key, 3600)
        return result

    monkeypatch.setattr(redis, "ttl", gaining_expiry)
    owner.run_due(now=100)
    assert reads >= 1
    assert redis.lrange(key, 0, -1) == ["wake"]
    assert redis.ttl(key) > 0


@pytest.mark.feature("scheduler-wake-reap-bounded-scan")
def test_a_sparse_namespace_reads_only_one_scan_page_per_pass(
    scheduler: tuple[Scheduler, fakeredis.FakeRedis], monkeypatch: pytest.MonkeyPatch
) -> None:
    owner, redis = scheduler
    key = owner.key("wake:sparse")
    redis.rpush(key, "wake")
    scan = Mock(side_effect=[(1, []), (2, []), (0, [key])])
    monkeypatch.setattr(redis, "scan", scan)
    for now in range(2):
        assert owner.run_due(now=now) == 0
        assert scan.call_count == now + 1
        assert redis.lrange(key, 0, -1) == ["wake"]
    owner.run_due(now=2)
    assert scan.call_count == 3
    assert redis.exists(key) == 0
    assert [call.kwargs["cursor"] for call in scan.call_args_list] == [0, 1, 2]


@pytest.mark.feature("scheduler-orphan-wake-reap")
def test_expiry_gained_after_client_ttl_response_is_not_deleted(
    scheduler: tuple[Scheduler, fakeredis.FakeRedis], monkeypatch: pytest.MonkeyPatch
) -> None:
    owner, redis = scheduler
    key = owner.key("wake:last-race")
    redis.rpush(key, "wake")
    attempts = list[str]()
    pipeline_type = type(redis.pipeline())
    execute = pipeline_type.execute

    def expiry_before(command: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        attempts.append(key)
        redis.expire(key, 3600)
        return command(*args, **kwargs)

    def expiry_before_execute(pipe: Any, *args: Any, **kwargs: Any) -> Any:
        deleting = any(command[0] in ("EVAL", b"EVAL", "UNLINK", b"UNLINK") for command, _ in pipe.command_stack)
        if deleting and not attempts:
            attempts.append(key)
            redis.expire(key, 3600)
        return execute(pipe, *args, **kwargs)

    monkeypatch.setattr(redis, "unlink", partial(expiry_before, redis.unlink))
    monkeypatch.setattr(redis, "eval", partial(expiry_before, redis.eval))
    monkeypatch.setattr(pipeline_type, "execute", expiry_before_execute)
    owner.run_due(now=100)
    assert attempts == [key]
    assert redis.lrange(key, 0, -1) == ["wake"]
    assert redis.ttl(key) > 0


@pytest.mark.feature("scheduler-orphan-wake-reap")
@pytest.mark.parametrize("payload", ["42", '{"key": []}', "operator text"])
def test_reap_accepts_binary_keys_and_arbitrary_timer_payloads(payload: str) -> None:
    import fakeredis

    redis = fakeredis.FakeRedis(decode_responses=False)
    owner = Scheduler(RedisStateStore(redis, "scheduler"), machine="binary")
    timer = owner.timer(owner="operator", payload=payload, delay=10000, now=0)
    timer.start(now=0)
    key = owner.key("wake:orphan")
    redis.rpush(key, "wake")
    assert owner.run_due(now=0) == 0
    assert redis.exists(key) == 0
    assert timer.state == "active"
