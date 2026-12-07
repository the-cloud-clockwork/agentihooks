from __future__ import annotations

import json
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.events.redis_state import RedisStateStore
from scripts.scheduler import lease
from scripts.scheduler.core import Scheduler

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
    evaluate = client.eval
    pipeline_type = type(client.pipeline())
    execute = pipeline_type.execute

    def scanning(*args: Any, **kwargs: Any) -> Any:
        result = scan(*args, **kwargs)
        if registration == "scan":
            register()
        return result

    def evaluating(*args: Any, **kwargs: Any) -> Any:
        if registration == "delete":
            register()
        return evaluate(*args, **kwargs)

    def executing(pipe: Any, *args: Any, **kwargs: Any) -> Any:
        commands = {
            command[0].decode() if isinstance(command[0], bytes) else command[0] for command, _ in pipe.command_stack
        }
        if registration == "delete" and commands & {"EVAL", "UNLINK"}:
            register()
        return execute(pipe, *args, **kwargs)

    monkeypatch.setattr(client, "scan", scanning)
    monkeypatch.setattr(client, "eval", evaluating)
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
    evaluate = client.eval
    pipeline_type = type(client.pipeline())
    execute = pipeline_type.execute
    leases: list[str] = []

    def observe() -> None:
        held = scheduler.document().get("lease", {})
        assert held.get("token")
        leases.append(held["token"])

    def evaluating(*args: Any, **kwargs: Any) -> Any:
        observe()
        return evaluate(*args, **kwargs)

    def executing(pipe: Any, *args: Any, **kwargs: Any) -> Any:
        commands = {
            command[0].decode() if isinstance(command[0], bytes) else command[0] for command, _ in pipe.command_stack
        }
        if commands & {"EVAL", "UNLINK"}:
            observe()
        return execute(pipe, *args, **kwargs)

    monkeypatch.setattr(client, "eval", evaluating)
    monkeypatch.setattr(pipeline_type, "execute", executing)
    assert scheduler.run_due(now=100) == 0
    assert len(leases) == 1
    assert client.exists(key) == 0
