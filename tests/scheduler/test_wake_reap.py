import json
from collections.abc import Iterator
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.events.redis_state import RedisStateStore
from scripts.hive import auth
from scripts.scheduler import lease
from scripts.scheduler.core import Scheduler
from scripts.swarm.keyspace import ROOT

pytestmark = pytest.mark.unit
PREFIX = f"{ROOT}:hive:m1:scheduler:automation-vm:wake:"


@pytest.fixture(params=[True, False])
def owner(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> tuple[Any, Scheduler]:
    import fakeredis

    monkeypatch.setenv("AGENTIHOOKS_DEPLOYMENT", "cloud")
    monkeypatch.setenv("AGENTIHOOKS_HIVE_ID", "m1")
    monkeypatch.setattr(lease, "Thread", Mock())
    client = fakeredis.FakeRedis(decode_responses=request.param)
    return client, Scheduler(RedisStateStore(client, "scheduler"), machine="automation-vm")


def text(key: str | bytes) -> str:
    return key.decode() if isinstance(key, bytes) else key


@pytest.mark.feature("hive-scheduler-orphan-wake-reap")
def test_idle_reap_drains_a_backlog_in_bounded_batches(
    owner: tuple[Any, Scheduler], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, scheduler = owner
    keys = [f"{PREFIX}{number}" for number in range(2001)]
    with client.pipeline() as pipe:
        for key in keys:
            pipe.rpush(key, "wake")
        pipe.execute()
    batches: list[tuple[str, ...]] = []
    pipeline_type = type(client.pipeline())
    execute = pipeline_type.execute

    def record(pipe: Any, *args: Any, **kwargs: Any) -> Any:
        for command, _ in pipe.command_stack:
            if text(command[0]).upper() == "UNLINK":
                batches.append(tuple(text(key) for key in command[1:]))
        return execute(pipe, *args, **kwargs)

    monkeypatch.setattr(pipeline_type, "execute", record)
    assert scheduler.run_due(now=100) == 0
    assert client.exists(*keys) == 0
    assert batches
    assert all(0 < len(batch) <= 1000 for batch in batches)
    assert {key for batch in batches for key in batch} == set(keys)


@pytest.mark.feature("hive-scheduler-orphan-wake-reap")
def test_reap_preserves_expiring_live_and_foreign_keys(owner: tuple[Any, Scheduler]) -> None:
    client, scheduler = owner
    protected = [
        PREFIX + "expires",
        PREFIX + "active",
        PREFIX + "ready",
        PREFIX + "fired",
        f"{ROOT}:hive:m2:scheduler:automation-vm:wake:foreign",
        f"{ROOT}:hive:m1:scheduler:other-machine:wake:foreign",
        f"{ROOT}:scheduler:automation-vm:wake:shared",
        f"{ROOT}:hive:m1:scheduler:automation-vm:other:value",
    ]
    for key in [*protected, PREFIX + "orphan"]:
        client.rpush(key, "wake")
    client.expire(protected[0], 600)
    client.set(PREFIX + "not-a-list", "keep")
    for status in ("active", "ready", "fired"):
        entry = scheduler.timer(owner="process", payload=json.dumps({"key": PREFIX + status}), delay=60, now=100)
        scheduler.update(entry.id, lambda row: row.__setitem__("state", status))
    assert scheduler.run_due(now=100) == 0
    assert client.exists(*protected) == len(protected)
    assert client.get(PREFIX + "not-a-list") in ("keep", b"keep")
    assert client.ttl(protected[0]) > 0
    assert client.exists(PREFIX + "orphan") == 0


@pytest.mark.feature("hive-scheduler-orphan-wake-reap")
def test_reap_preserves_lists_that_gain_expiry_before_unlink(
    owner: tuple[Any, Scheduler], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, scheduler = owner
    key = PREFIX + "racing-expiry"
    client.rpush(key, "wake")
    pipeline_type = type(client.pipeline())
    ttl = pipeline_type.ttl
    checked: list[str] = []

    def expiring(pipe: Any, name: str | bytes, *args: Any, **kwargs: Any) -> Any:
        if text(name) == key:
            checked.append(key)
            if len(checked) == 2:
                client.expire(key, 600)
        return ttl(pipe, name, *args, **kwargs)

    monkeypatch.setattr(pipeline_type, "ttl", expiring)
    assert scheduler.run_due(now=100) == 0
    assert checked
    assert client.exists(key) == 1
    assert client.ttl(key) > 0


@pytest.mark.feature("hive-scheduler-orphan-wake-reap")
def test_reap_refreshes_timer_references_after_discovery(
    owner: tuple[Any, Scheduler], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, scheduler = owner
    key = PREFIX + "new-waiter"
    client.rpush(key, "wake")
    scan = client.scan_iter
    registered: list[str] = []

    def registering(*args: Any, **kwargs: Any) -> Iterator[Any]:
        for found in scan(*args, **kwargs):
            if not registered:
                registered.append(
                    scheduler.timer(owner="process", payload=json.dumps({"key": key}), delay=60, now=100).id
                )
            yield found

    monkeypatch.setattr(client, "scan_iter", registering)
    assert scheduler.run_due(now=100) == 0
    assert registered
    assert client.exists(key) == 1


@pytest.mark.feature("hive-scheduler-orphan-wake-reap")
def test_reap_rechecks_ownership_even_if_scan_returns_a_foreign_key(
    owner: tuple[Any, Scheduler], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, scheduler = owner
    foreign = f"{ROOT}:hive:m2:scheduler:automation-vm:wake:foreign"
    client.rpush(foreign, "keep")
    client.rpush(PREFIX + "orphan", "wake")
    scan = client.scan_iter

    def broad(*args: Any, **kwargs: Any) -> Iterator[Any]:
        yield foreign
        yield from scan(*args, **kwargs)

    monkeypatch.setattr(client, "scan_iter", broad)
    assert scheduler.run_due(now=100) == 0
    assert client.exists(foreign) == 1
    assert client.exists(PREFIX + "orphan") == 0


@pytest.mark.feature("hive-scheduler-orphan-wake-reap")
def test_idle_wake_maintenance_runs_at_the_hour_boundary(
    owner: tuple[Any, Scheduler], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, scheduler = owner
    scan = Mock(wraps=client.scan_iter)
    monkeypatch.setattr(client, "scan_iter", scan)
    assert scheduler.run_due(now=100) == 0
    first = scan.call_count
    assert first > 0
    client.rpush(PREFIX + "later", "wake")
    assert scheduler.run_due(now=3699) == 0
    assert scan.call_count == first
    assert client.exists(PREFIX + "later") == 1
    assert scheduler.run_due(now=3700) == 0
    assert client.exists(PREFIX + "later") == 0


@pytest.mark.feature("hive-scheduler-orphan-wake-reap")
def test_lost_dispatch_lease_prevents_wake_deletion(
    owner: tuple[Any, Scheduler], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, scheduler = owner
    key = PREFIX + "keep"
    client.rpush(key, "wake")
    entry = scheduler.timer(owner="operator", payload="due", delay=0, now=100)
    entry.start(now=100)
    deliver = scheduler._deliver

    def lapsing(entry_id: str, now: float, held: lease.Lease) -> None:
        deliver(entry_id, now, held)
        scheduler.change(lambda document: document["lease"].__setitem__("expires", 0))

    monkeypatch.setattr(scheduler, "_deliver", lapsing)
    with pytest.raises(lease.LostLock):
        scheduler.run_due(now=100)
    assert client.exists(key) == 1


@pytest.mark.feature("hive-scheduler-orphan-wake-reap")
def test_member_grant_allows_only_its_own_scheduler_unlink() -> None:
    import fakeredis
    from redis.exceptions import NoPermissionError

    server = fakeredis.FakeServer()
    admin = fakeredis.FakeRedis(server=server, decode_responses=True)
    admin.acl_setuser(
        "hive-member", enabled=True, nopass=True, categories=auth.ACL_CATEGORIES, keys=auth._acl_keys("m1")
    )
    member = fakeredis.FakeRedis(server=server, decode_responses=True, username="hive-member")
    member.auth("", username="hive-member")
    own = f"{ROOT}:hive:m1:scheduler:automation-vm:wake:own"
    foreign = f"{ROOT}:hive:m2:scheduler:automation-vm:wake:foreign"
    admin.rpush(own, "wake")
    admin.rpush(foreign, "keep")
    assert member.unlink(own) == 1
    with pytest.raises(NoPermissionError):
        member.unlink(foreign)
    assert admin.exists(foreign) == 1


@pytest.mark.feature("hive-scheduler-orphan-wake-reap")
@pytest.mark.parametrize("change", ["timer", "renew"])
def test_wake_reap_retries_state_changes_before_unlink(
    owner: tuple[Any, Scheduler], monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    client, scheduler = owner
    key = PREFIX + "racing"
    client.rpush(key, "wake")
    client.rpush(PREFIX + "orphan", "wake")
    pipeline_type = type(client.pipeline())
    execute = pipeline_type.execute
    changed = []

    def racing(pipe: Any, *args: Any, **kwargs: Any) -> Any:
        if not changed and any(text(command[0]) == "UNLINK" for command, _ in pipe.command_stack):
            changed.append(True)
            if change == "timer":
                scheduler.timer(owner="process", payload=json.dumps({"key": key}), delay=60, now=100)
            else:
                token = scheduler.document()["lease"]["token"]
                lease.renew(scheduler.state, lease.Lease(scheduler.name("entries"), token))
        return execute(pipe, *args, **kwargs)

    monkeypatch.setattr(pipeline_type, "execute", racing)
    assert scheduler.run_due(now=100) == 0
    assert changed
    assert client.exists(PREFIX + "orphan") == 0
    assert client.exists(key) == (1 if change == "timer" else 0)


@pytest.mark.feature("hive-scheduler-orphan-wake-reap")
def test_wake_reap_batches_fact_reads_and_rechecks_list_type(
    owner: tuple[Any, Scheduler], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, scheduler = owner
    key = PREFIX + "changed-type"
    client.rpush(key, "wake")
    pipeline_type = type(client.pipeline())
    watch = pipeline_type.watch
    read_type = pipeline_type.type
    changed = []

    def replacing(pipe: Any, *args: Any, **kwargs: Any) -> Any:
        if not changed and key in args:
            changed.append(True)
            client.set(key, "keep")
        return watch(pipe, *args, **kwargs)

    def batched(pipe: Any, *args: Any, **kwargs: Any) -> Any:
        assert not pipe.watching
        return read_type(pipe, *args, **kwargs)

    monkeypatch.setattr(pipeline_type, "watch", replacing)
    monkeypatch.setattr(pipeline_type, "type", batched)
    assert scheduler.run_due(now=100) == 0
    assert changed
    assert client.get(key) in ("keep", b"keep")
