from __future__ import annotations

from collections.abc import Iterator
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.events.redis_state import WRITE_TRIES, RedisStateStore
from scripts.events.scheduler_state import unlink_wakes
from scripts.scheduler import lease
from scripts.scheduler.core import Scheduler

pytestmark = pytest.mark.unit


@pytest.fixture(params=[True, False])
def owner(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[RedisStateStore, lease.Lease, str]]:
    import fakeredis

    monkeypatch.setenv("AGENTIHOOKS_DEPLOYMENT", "cloud")
    monkeypatch.setenv("AGENTIHOOKS_HIVE_ID", "member")
    monkeypatch.setattr(lease, "Thread", Mock())
    state = RedisStateStore(fakeredis.FakeRedis(decode_responses=request.param), "wake-adapter")
    scheduler = Scheduler(state, machine="automation")
    with lease.dispatch_lock(state, scheduler.name("entries")) as held:
        yield state, held, scheduler.key("wake:")


@pytest.mark.feature("scheduler-orphan-wake-reap")
@pytest.mark.parametrize("kind", ["list", "string", "expiring", "missing"])
def test_atomic_cleanup_deletes_only_persistent_lists(
    owner: tuple[RedisStateStore, lease.Lease, str], kind: str
) -> None:
    state, held, prefix = owner
    key = prefix + "candidate"
    if kind == "string":
        state.redis.set(key, "keep")
    elif kind != "missing":
        state.redis.rpush(key, "wake")
    if kind == "expiring":
        state.redis.expire(key, 3600)
    assert unlink_wakes(state, [key], held, lambda: set()) is True
    assert state.redis.exists(key) == int(kind in ("string", "expiring"))


@pytest.mark.feature("scheduler-orphan-wake-reap")
@pytest.mark.parametrize("all_live", [True, False])
def test_atomic_cleanup_preserves_current_live_references(
    owner: tuple[RedisStateStore, lease.Lease, str], all_live: bool
) -> None:
    state, held, prefix = owner
    live, orphan = prefix + "live", prefix + "orphan"
    state.redis.rpush(live, "wake")
    state.redis.rpush(orphan, "wake")
    references = {live, orphan} if all_live else {live}
    assert unlink_wakes(state, [live, orphan], held, lambda: references) is True
    assert state.redis.exists(live) == 1
    assert state.redis.exists(orphan) == int(all_live)


@pytest.mark.feature("scheduler-orphan-wake-reap")
def test_atomic_cleanup_refreshes_references_after_a_state_write(
    owner: tuple[RedisStateStore, lease.Lease, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    state, held, prefix = owner
    live, orphan = prefix + "live", prefix + "orphan"
    state.redis.rpush(live, "wake")
    state.redis.rpush(orphan, "wake")
    pipeline_type = type(state.redis.pipeline())
    execute = pipeline_type.execute
    changed = False

    def references() -> set[str]:
        entry = state.get("live-reference")
        return {entry.value.decode()} if entry is not None else set()

    def executing(pipe: Any, *args: Any, **kwargs: Any) -> Any:
        nonlocal changed
        deleting = any(command[0] in ("EVAL", b"EVAL") for command, _ in pipe.command_stack)
        if deleting and not changed:
            changed = True
            state.create("live-reference", live.encode())
        return execute(pipe, *args, **kwargs)

    monkeypatch.setattr(pipeline_type, "execute", executing)
    assert unlink_wakes(state, [live, orphan], held, references) is True
    assert changed
    assert state.redis.exists(live) == 1
    assert state.redis.exists(orphan) == 0


@pytest.mark.feature("scheduler-orphan-wake-reap")
@pytest.mark.parametrize("change", ["state", "candidate"])
def test_atomic_cleanup_defers_after_bounded_contention_then_retries(
    owner: tuple[RedisStateStore, lease.Lease, str], monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    state, held, prefix = owner
    key = prefix + "contended"
    state.redis.rpush(key, "wake")
    pipeline_type = type(state.redis.pipeline())
    execute = pipeline_type.execute
    blocked = True
    attempts = list[int]()

    def executing(pipe: Any, *args: Any, **kwargs: Any) -> Any:
        deleting = any(command[0] in ("EVAL", b"EVAL") for command, _ in pipe.command_stack)
        if deleting and blocked:
            attempts.append(1)
            if change == "state":
                state.create(f"changed-{len(attempts)}", b"write")
            else:
                state.redis.rpush(key, "new")
        return execute(pipe, *args, **kwargs)

    monkeypatch.setattr(pipeline_type, "execute", executing)
    assert unlink_wakes(state, [key], held, lambda: set()) is False
    assert len(attempts) == WRITE_TRIES
    assert state.redis.exists(key) == 1
    blocked = False
    assert unlink_wakes(state, [key], held, lambda: set()) is True
    assert state.redis.exists(key) == 0


@pytest.mark.feature("scheduler-orphan-wake-reap")
def test_atomic_cleanup_rejects_a_released_lease(owner: tuple[RedisStateStore, lease.Lease, str]) -> None:
    state, held, prefix = owner
    key = prefix + "keep"
    state.redis.rpush(key, "wake")
    lease.release(state, held)
    with pytest.raises(lease.LostLock):
        unlink_wakes(state, [key], held, lambda: set())
    assert state.redis.exists(key) == 1
