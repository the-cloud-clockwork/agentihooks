import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from contextvars import copy_context
from typing import Any

import pytest

from scripts.swarm import timing
from scripts.swarm.health import panic_call, spawn_stall
from tests.swarm.test_cli import env as env
from tests.swarm.test_spawn_stall import stalled as stalled

pytestmark = pytest.mark.unit


@pytest.fixture
def finalizers(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    calls: list[str] = []
    monkeypatch.setattr(spawn_stall.panic, "tick_pass", lambda *args: ())
    monkeypatch.setattr(panic_call, "step", lambda *args: ())
    monkeypatch.setattr(spawn_stall, "observe", lambda *args: calls.append("observe"))
    monkeypatch.setattr(spawn_stall, "deliver", lambda *args: calls.append("deliver"))
    monkeypatch.setattr(spawn_stall, "findings", lambda *args: [])
    return calls


def fail(error: RuntimeError) -> None:
    with timing.tick("sw"):
        timing.call(raise_error, error)


def raise_error(error: RuntimeError) -> None:
    raise error


def watched(stalled: Any) -> Any:
    store, ledger, runtime, clock, _ = stalled
    return spawn_stall.watch(store, "sw", ledger, lambda: clock[0], runtime)


@pytest.mark.feature("spawn-stall-watch-context-cleanup")
def test_same_context_exit_restores_the_previous_handler(stalled: Any, finalizers: list[str]) -> None:
    failures: list[str] = []

    def previous(step: str, error: BaseException) -> None:
        failures.append(str(error))

    token = timing.ON_FAILURE.set(previous)
    try:
        with watched(stalled):
            assert timing.ON_FAILURE.get() is not previous
        assert timing.ON_FAILURE.get() is previous
        assert failures == []
        assert finalizers == ["observe", "deliver"]
    finally:
        timing.ON_FAILURE.reset(token)


@pytest.mark.parametrize("has_previous", [False, True])
@pytest.mark.feature("spawn-stall-watch-context-cleanup")
def test_worker_entry_and_caller_close_retire_inherited_watches(
    stalled: Any, finalizers: list[str], has_previous: bool
) -> None:
    failures: list[str] = []

    def previous(step: str, error: BaseException) -> None:
        failures.append(str(error))

    owner = copy_context()
    owner.run(timing.ON_FAILURE.set, previous if has_previous else None)
    caller = timing.ON_FAILURE.get()
    stack = ExitStack()
    with ThreadPoolExecutor(max_workers=1) as workers:
        workers.submit(owner.run, stack.enter_context, watched(stalled)).result()
    inherited = owner.run(copy_context)
    error = RuntimeError("original worker failure")
    with pytest.raises(RuntimeError) as caught:
        owner.run(fail, error)
    assert caught.value is error
    store = stalled[0]
    key = store.key("sw", "tick-failure")
    recorded = store.redis.get(key)
    assert json.loads(recorded)["error"] == "RuntimeError: original worker failure"
    stack.close()
    assert finalizers == ["observe", "deliver"]
    assert timing.ON_FAILURE.get() is caller
    for context in (owner, inherited):
        with pytest.raises(RuntimeError, match="after close"):
            context.run(fail, RuntimeError("after close"))
        assert store.redis.get(key) == recorded
    assert failures == (["after close", "after close"] if has_previous else [])


@pytest.mark.feature("spawn-stall-watch-context-cleanup")
def test_closing_an_outer_watch_preserves_the_active_inner_watch(stalled: Any, finalizers: list[str]) -> None:
    outer, inner = ExitStack(), ExitStack()
    owner = copy_context()
    owner.run(outer.enter_context, watched(stalled))
    owner.run(inner.enter_context, watched(stalled))
    outer.close()
    with pytest.raises(RuntimeError, match="inner failure"):
        owner.run(fail, RuntimeError("inner failure"))
    store = stalled[0]
    key = store.key("sw", "tick-failure")
    recorded = store.redis.get(key)
    assert json.loads(recorded)["error"] == "RuntimeError: inner failure"
    inner.close()
    with pytest.raises(RuntimeError, match="after both close"):
        owner.run(fail, RuntimeError("after both close"))
    assert store.redis.get(key) == recorded
    assert finalizers == ["observe", "deliver", "observe", "deliver"]
