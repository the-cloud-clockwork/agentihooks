from __future__ import annotations

import asyncio
import json
from contextlib import nullcontext
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.events.redis_state import RedisStateStore
from scripts.scheduler import lease
from scripts.scheduler.core import Scheduler
from scripts.scheduler.wake_reap import WakeReaper, live_keys

pytestmark = pytest.mark.unit


@pytest.fixture(params=[True, False])
def owner(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> tuple[Scheduler, Any]:
    import fakeredis

    monkeypatch.setenv("AGENTIHOOKS_DEPLOYMENT", "cloud")
    monkeypatch.setenv("AGENTIHOOKS_HIVE_ID", "member")
    monkeypatch.setattr(lease, "Thread", Mock())
    client = fakeredis.FakeRedis(decode_responses=request.param)
    return Scheduler(RedisStateStore(client, "scheduler-member"), machine="automation"), client


@pytest.mark.feature("scheduler-orphan-wake-reap")
@pytest.mark.parametrize("registration", ["scan", "delete"])
def test_a_timer_registered_during_cleanup_keeps_its_wake_list(
    owner: tuple[Scheduler, Any], monkeypatch: pytest.MonkeyPatch, registration: str
) -> None:
    scheduler, client = owner
    key = scheduler.key("wake:new-waiter")
    orphan = scheduler.key("wake:orphan")
    client.rpush(key, "wake")
    client.rpush(orphan, "wake")
    registered: list[str] = []

    def register() -> None:
        if not registered:
            timer = scheduler.timer(owner="process", payload=json.dumps({"key": key}), delay=60, now=100)
            registered.append(timer.id)
            timer.start(now=100)

    scan = client.scan
    pipeline_type = type(client.pipeline())
    execute = pipeline_type.execute

    def scanning(*args: Any, **kwargs: Any) -> Any:
        result = scan(*args, **kwargs)
        if registration == "scan":
            register()
        return result

    def executing(pipe: Any, *args: Any, **kwargs: Any) -> Any:
        commands = {
            command[0].decode() if isinstance(command[0], bytes) else command[0] for command, _ in pipe.command_stack
        }
        if registration == "delete" and commands & {"EVAL", "UNLINK"}:
            register()
        return execute(pipe, *args, **kwargs)

    monkeypatch.setattr(client, "scan", scanning)
    monkeypatch.setattr(pipeline_type, "execute", executing)
    assert scheduler.run_due(now=100) == 0
    assert registered
    assert client.exists(key) == 1
    assert client.exists(orphan) == 0
    assert scheduler.get(registered[0]).state == "active"


@pytest.mark.feature("scheduler-orphan-wake-reap")
def test_idle_wake_deletion_holds_the_dispatch_lease(
    owner: tuple[Scheduler, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    scheduler, client = owner
    key = scheduler.key("wake:orphan")
    client.rpush(key, "wake")
    pipeline_type = type(client.pipeline())
    execute = pipeline_type.execute
    acquire = lease.acquire
    acquired = list[str]()
    observed = list[str]()

    def acquiring(*args: Any, **kwargs: Any) -> lease.Lease:
        held = acquire(*args, **kwargs)
        acquired.append(held.token)
        return held

    def executing(pipe: Any, *args: Any, **kwargs: Any) -> Any:
        commands = {
            command[0].decode() if isinstance(command[0], bytes) else command[0] for command, _ in pipe.command_stack
        }
        if commands & {"EVAL", "UNLINK"}:
            token = scheduler.document()["lease"]["token"]
            assert token == acquired[-1]
            observed.append(token)
        return execute(pipe, *args, **kwargs)

    monkeypatch.setattr(lease, "acquire", acquiring)
    monkeypatch.setattr(pipeline_type, "execute", executing)
    assert scheduler.run_due(now=100) == 0
    assert len(acquired) == 1
    assert observed == acquired
    assert "lease" not in scheduler.document()
    assert client.exists(key) == 0


@pytest.mark.feature("scheduler-orphan-wake-reap")
def test_idle_wakes_referenced_by_live_timers_write_no_lease(owner: tuple[Scheduler, Any]) -> None:
    scheduler, client = owner
    key = scheduler.key("wake:live")
    timer = scheduler.timer(owner="process", payload=json.dumps({"key": key}), delay=60, now=100)
    timer.start(now=100)
    client.rpush(key, "wake")
    before = scheduler.state.get(scheduler.name("entries"))
    assert scheduler.run_due(now=100) == 0
    assert scheduler.state.get(scheduler.name("entries")) == before
    assert client.exists(key) == 1


@pytest.mark.feature("scheduler-orphan-wake-reap")
@pytest.mark.parametrize("failure", ["busy", "conflict"])
async def test_busy_or_conflicted_idle_cleanup_still_collects_completed_runs(
    owner: tuple[Scheduler, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path, failure: str
) -> None:
    from redis.exceptions import WatchError

    from scripts.events.redis_state import WRITE_TRIES
    from scripts.scheduler import service

    scheduler, client = owner
    key = scheduler.key("wake:orphan")
    client.rpush(key, "wake")
    pipeline_type = type(client.pipeline())
    execute = pipeline_type.execute
    blocked = True
    attempts = list[int]()
    loop = asyncio.get_running_loop()
    stop = asyncio.Event()
    run_due = scheduler.run_due
    collected = Mock()

    def executing(pipe: Any, *args: Any, **kwargs: Any) -> Any:
        deleting = any(command[0] in ("EVAL", b"EVAL", "UNLINK", b"UNLINK") for command, _ in pipe.command_stack)
        if blocked and failure == "conflict" and deleting:
            attempts.append(1)
            raise WatchError("scheduler state changed")
        return execute(pipe, *args, **kwargs)

    def once() -> int:
        try:
            return run_due(now=100)
        finally:
            loop.call_soon_threadsafe(stop.set)

    monkeypatch.setattr(pipeline_type, "execute", executing)
    monkeypatch.setattr(service, "runtime_dir", lambda *_args: tmp_path)
    monkeypatch.setattr(scheduler, "run_due", once)
    monkeypatch.setattr(scheduler, "collect_runs", collected)
    with (
        lease.dispatch_lock(scheduler.state, scheduler.name("entries")) if failure == "busy" else nullcontext() as held
    ):
        assert await service.run(scheduler, stop) is False
        collected.assert_called_once_with()
        assert client.exists(key) == 1
        if held is not None:
            assert scheduler.document()["lease"]["token"] == held.token
    if failure == "conflict":
        assert len(attempts) == WRITE_TRIES
    blocked = False
    assert run_due(now=101) == 0
    assert client.exists(key) == 0


@pytest.mark.feature("scheduler-orphan-wake-reap")
def test_discovery_limits_its_request_to_owner_lists(
    owner: tuple[Scheduler, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    scheduler, client = owner
    state = scheduler.state
    assert isinstance(state, RedisStateStore)
    prefix = scheduler.key("wake:")
    own = prefix + "orphan"
    foreign = Scheduler(state, machine="other").key("wake:foreign")
    client.rpush(own, "wake")
    client.rpush(foreign, "keep")
    client.set(prefix + "string", "keep")
    scan = Mock(wraps=client.scan)
    monkeypatch.setattr(client, "scan", scan)
    reaper = WakeReaper(state, scheduler.name("entries"), prefix)
    reaper.run(100)
    request = scan.call_args.kwargs
    assert request["match"] == prefix + "*"
    assert isinstance(request["_type"], str)
    assert request["_type"].lower() == "list"
    assert client.exists(own) == 0
    assert client.exists(foreign) == 1
    assert client.get(prefix + "string") in ("keep", b"keep")


@pytest.mark.feature("scheduler-wake-reap-bounded-scan")
def test_a_scan_page_larger_than_its_hint_still_deletes_at_most_one_thousand(
    owner: tuple[Scheduler, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    scheduler, client = owner
    state = scheduler.state
    assert isinstance(state, RedisStateStore)
    prefix = scheduler.key("wake:")
    keys = [prefix + str(number) for number in range(1001)]
    for key in keys:
        client.rpush(key, "wake")
    scan = Mock(return_value=(0, keys))
    monkeypatch.setattr(client, "scan", scan)
    reaper = WakeReaper(state, scheduler.name("entries"), prefix)
    reaper.run(100)
    assert sum(client.exists(key) for key in keys) == 1
    assert scan.call_count == 1
    reaper.run(101)
    assert sum(client.exists(key) for key in keys) == 0
    assert scan.call_count == 1


@pytest.mark.feature("scheduler-orphan-wake-reap")
@pytest.mark.parametrize("failure", ["busy", "conflict"])
def test_a_contended_batch_is_retried_before_the_next_hour(
    owner: tuple[Scheduler, Any], monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    from scripts.events.bus import StateConflict

    scheduler, client = owner
    state = scheduler.state
    assert isinstance(state, RedisStateStore)
    key = scheduler.key("wake:orphan")
    client.rpush(key, "wake")
    acquire = lease.acquire
    blocked = True

    def acquiring(*args: Any, **kwargs: Any) -> lease.Lease:
        if blocked:
            error = lease.Busy if failure == "busy" else StateConflict
            raise error("cleanup contention")
        return acquire(*args, **kwargs)

    monkeypatch.setattr(lease, "acquire", acquiring)
    reaper = WakeReaper(state, scheduler.name("entries"), scheduler.key("wake:"))
    reaper.run(100)
    assert client.exists(key) == 1
    blocked = False
    reaper.run(101)
    assert client.exists(key) == 0


@pytest.mark.feature("scheduler-orphan-wake-reap")
def test_live_reference_discovery_continues_after_an_invalid_payload() -> None:
    prefix = "owner:wake:"
    entries = {
        "invalid": {"payload": "not-json"},
        "live": {"payload": json.dumps({"key": prefix + "referenced"})},
        "array": {"payload": "[]"},
        "later": {"payload": json.dumps({"key": prefix + "last"})},
    }
    assert live_keys(entries, prefix) == {
        prefix + "invalid",
        prefix + "live",
        prefix + "array",
        prefix + "later",
        prefix + "referenced",
        prefix + "last",
    }
