"""Spawn stall watch lifetime when its commands site hook opens it on a copied worker context."""

import contextvars
import json
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack

import pytest

from scripts.swarm import timing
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
def test_a_watch_closed_in_its_own_context_restores_the_previous_callback(stalled):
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
def test_a_watch_opened_on_a_worker_context_closes_from_the_caller_and_leaves_no_live_callback(stalled):
    store, ledger, runtime, clock, _ = stalled
    earlier: list[str] = []
    previous = recorder(earlier)
    watching = ExitStack()
    with timing.tick("sw"):
        token = timing.ON_FAILURE.set(previous)
        try:
            worker = contextvars.copy_context()
            watched = spawn_stall.watch(store, "sw", ledger, lambda: clock[0], runtime)
            with ThreadPoolExecutor(1) as pool:
                pool.submit(worker.run, watching.enter_context, watched).result()
                inherited = pool.submit(worker.run, contextvars.copy_context).result()
                pool.submit(inherited.run, fail_step, RuntimeError("inside")).result()
            watching.close()
            assert timing.ON_FAILURE.get() is previous
            worker.run(fail_step, RuntimeError("after"))
            inherited.run(fail_step, RuntimeError("inherited after"))
        finally:
            timing.ON_FAILURE.reset(token)
    assert earlier == [STEP, STEP]
    assert stored_failure(stalled) == "RuntimeError: inside"
    assert spawn_stall.read(store, "sw")["at"] == clock[0]
