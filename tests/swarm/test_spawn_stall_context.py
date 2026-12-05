"""Spawn stall watch lifetime when its commands site hook opens it on a copied worker context."""

import contextvars
import json
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from typing import Any

import pytest

from scripts.swarm import panic, timing
from scripts.swarm.health import spawn_stall
from tests.swarm.test_cli import env as env
from tests.swarm.test_spawn_stall import stalled as stalled

pytestmark = pytest.mark.unit


def raise_it(error: BaseException) -> None:
    """Raise ``error`` as a step body."""
    raise error


STEP = timing.named(raise_it)


def fail_step(error: BaseException) -> None:
    """Run a timed step that raises ``error`` and swallow it once it propagates."""
    with pytest.raises(type(error)):
        timing.call(raise_it, error)


def propagate(error: BaseException) -> None:
    """Run an inner timed step that raises ``error``, so the same error leaves this step too."""
    timing.call(raise_it, error)


def fail_nested(error: BaseException) -> None:
    """Run a timed step whose inner timed step raises ``error`` and swallow it once it leaves both."""
    with pytest.raises(type(error)):
        timing.call(propagate, error)


def recorder(earlier: list[str]) -> Callable[[str, BaseException], None]:
    """Return a failure callback that appends each failed step name to ``earlier``."""

    def previous(step: str, error: BaseException) -> None:
        earlier.append(step)

    return previous


def stored_failure(stalled: tuple) -> str:
    """Return the error text the watch stored as the swarm's last tick failure."""
    store = stalled[0]
    return json.loads(store.redis.get(store.key("sw", "tick-failure")))["error"]


@pytest.mark.feature("spawn-stall-watch-closes-across-contexts")
def test_a_watch_closed_in_its_own_context_restores_the_previous_callback(stalled: tuple) -> None:
    store, ledger, runtime, clock, _ = stalled
    earlier: list[str] = []
    previous = recorder(earlier)
    with timing.tick("sw"):
        token = timing.ON_FAILURE.set(previous)
        try:
            with spawn_stall.watch(store, "sw", ledger, lambda: clock[0], runtime):
                fail_step(RuntimeError("inside"))
            assert timing.ON_FAILURE.get() is previous
            fail_step(RuntimeError("after"))
        finally:
            timing.ON_FAILURE.reset(token)
    assert earlier == [STEP]
    assert stored_failure(stalled) == "RuntimeError: inside"
    assert spawn_stall.read(store, "sw")["at"] == clock[0]


@pytest.mark.feature("spawn-stall-watch-closes-across-contexts")
def test_a_watch_opened_on_a_worker_context_closes_from_the_caller_and_leaves_no_live_callback(
    stalled: tuple, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, ledger, runtime, clock, _ = stalled
    earlier: list[str] = []
    previous = recorder(earlier)
    observed: list[int] = []
    observe = spawn_stall.observe

    def counted(*args: Any) -> dict:
        observed.append(args[3])
        return observe(*args)

    monkeypatch.setattr(spawn_stall, "observe", counted)
    watching = ExitStack()
    with timing.tick("sw"):
        token = timing.ON_FAILURE.set(previous)
        try:
            worker = contextvars.copy_context()
            watched = spawn_stall.watch(store, "sw", ledger, lambda: clock[0], runtime)
            with ThreadPoolExecutor(1) as pool:
                pool.submit(worker.run, watching.enter_context, watched).result()
                inherited = pool.submit(worker.run, contextvars.copy_context).result()
                pool.submit(inherited.run, fail_nested, RuntimeError("inside")).result()
            watching.close()
            assert timing.ON_FAILURE.get() is previous
            worker.run(fail_step, RuntimeError("after"))
            inherited.run(fail_step, RuntimeError("inherited after"))
        finally:
            timing.ON_FAILURE.reset(token)
    assert earlier == [STEP, STEP]
    assert stored_failure(stalled) == "RuntimeError: inside"
    assert panic.errors_by_category(store, "sw", 0) == {"RuntimeError": 1}
    assert observed == [clock[0]]
    assert spawn_stall.read(store, "sw")["at"] == clock[0]


def tagged(name: str, calls: list[tuple[str, str, BaseException]]) -> Callable[[str, BaseException], None]:
    """Return a failure callback that records ``name`` with each failed step and its error in ``calls``."""

    def callback(step: str, error: BaseException) -> None:
        calls.append((name, step, error))

    return callback


def report(step: str, error: BaseException) -> None:
    """Hand a failure to the current context's failure callback, as a failing step does."""
    if (callback := timing.ON_FAILURE.get()) is not None:
        callback(step, error)


@pytest.mark.feature("spawn-stall-watch-closes-across-contexts")
def test_an_inner_scope_closed_from_the_caller_falls_back_to_its_open_outer_scope() -> None:
    calls: list[tuple[str, str, BaseException]] = []
    error = RuntimeError("boom")
    outer, inner = ExitStack(), ExitStack()
    worker = contextvars.copy_context()
    worker.run(outer.enter_context, timing.on_failure(tagged("outer", calls)))
    nested = worker.run(contextvars.copy_context)
    nested.run(inner.enter_context, timing.on_failure(tagged("inner", calls)))
    nested.run(report, "first", error)
    inner.close()
    nested.run(report, "second", error)
    outer.close()
    nested.run(report, "third", error)
    worker.run(report, "fourth", error)
    assert calls == [("inner", "first", error), ("outer", "second", error)]
    assert timing.ON_FAILURE.get() is None


@pytest.mark.feature("spawn-stall-watch-closes-across-contexts")
def test_an_outer_scope_closed_from_the_caller_keeps_an_open_inner_scope() -> None:
    calls: list[tuple[str, str, BaseException]] = []
    error = RuntimeError("boom")
    outer, inner = ExitStack(), ExitStack()
    worker = contextvars.copy_context()
    worker.run(outer.enter_context, timing.on_failure(tagged("outer", calls)))
    nested = worker.run(contextvars.copy_context)
    nested.run(inner.enter_context, timing.on_failure(tagged("inner", calls)))
    outer.close()
    nested.run(report, "first", error)
    worker.run(report, "second", error)
    inner.close()
    nested.run(report, "third", error)
    assert calls == [("inner", "first", error)]
    assert timing.ON_FAILURE.get() is None


@pytest.mark.feature("spawn-stall-watch-closes-across-contexts")
def test_a_new_scope_skips_the_closed_scopes_its_context_still_holds() -> None:
    calls: list[tuple[str, str, BaseException]] = []
    error = RuntimeError("boom")
    base = tagged("base", calls)
    outer, inner = ExitStack(), ExitStack()
    worker = contextvars.copy_context()
    worker.run(timing.ON_FAILURE.set, base)
    worker.run(outer.enter_context, timing.on_failure(tagged("outer", calls)))
    worker.run(inner.enter_context, timing.on_failure(tagged("inner", calls)))
    outer.close()
    inner.close()
    latest = ExitStack()
    worker.run(latest.enter_context, timing.on_failure(tagged("latest", calls)))
    scope = worker.run(timing.ON_FAILURE.get)
    assert isinstance(scope, timing.FailureScope) and scope.previous is base
    latest.close()
    worker.run(report, "after", error)
    assert calls == [("base", "after", error)]


class RefusingVar:
    """A failure variable whose reset fails for a reason other than a token from another context."""

    def get(self) -> None:
        """Hold no callback."""
        return None

    def set(self, value: object) -> object:
        """Return a token for ``value``."""
        return object()

    def reset(self, token: object) -> None:
        """Refuse every ``token``."""
        raise RuntimeError("token already used")


@pytest.mark.feature("spawn-stall-watch-closes-across-contexts")
def test_a_reset_failing_for_another_reason_still_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(timing, "ON_FAILURE", RefusingVar())
    with pytest.raises(RuntimeError, match="token already used"), timing.on_failure(tagged("scope", [])):
        pass
