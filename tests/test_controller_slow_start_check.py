"""The fresh session check that a controller start rides out a store that does not answer at once."""

from collections.abc import Callable
from contextlib import suppress
from typing import Any

import pytest

from scripts.feature_checks import controller_slow_start
from scripts.storage.errors import StoreSilent
from scripts.swarm import controller, fresh_proof, redis_grace

pytestmark = pytest.mark.unit


@pytest.mark.feature("controller-start-rides-out-slow-store")
@pytest.mark.parametrize("fault", ["", "tried once", "pause not growing", "lead not renewed", "past the replica beat"])
def test_the_slow_start_check_needs_a_bounded_retry(monkeypatch: pytest.MonkeyPatch, fault: str) -> None:
    def once(step: Callable[[], Any], *rest: Any) -> Any:
        return step()

    started = getattr(controller, "_started")

    def unrenewed(step: Callable[[], Any], environ: Any, lock: Any, outage: Any) -> Any:
        return started(step, environ, None, outage)

    def late(outage: redis_grace.Outage) -> bool:
        outage.since = outage.clock() if outage.since is None else outage.since
        return outage.clock() - outage.since < controller_slow_start.GRACE_S

    if fault == "tried once":
        monkeypatch.setattr(controller, "_started", once)
    elif fault == "pause not growing":
        monkeypatch.setattr(controller, "LONGEST_START_PAUSE_S", controller.START_PAUSE_S)
    elif fault == "lead not renewed":
        monkeypatch.setattr(controller, "_started", unrenewed)
    elif fault == "past the replica beat":
        monkeypatch.setattr(redis_grace.Outage, "tolerated", late)
    assert controller_slow_start.rides_out() is not bool(fault)
    assert fresh_proof._observe("controller-start-slow-store") is not bool(fault)


@pytest.mark.feature("controller-start-rides-out-slow-store")
def test_the_slow_start_check_ends_a_start_that_retries_without_end(monkeypatch: pytest.MonkeyPatch) -> None:
    def endless(step: Callable[[], Any], *rest: Any) -> Any:
        for _ in range(1000):
            with suppress(StoreSilent):
                return step()
        pytest.fail("the check let a start retry a thousand times")

    monkeypatch.setattr(controller, "_started", endless)
    assert controller_slow_start.rides_out() is False


@pytest.mark.feature("controller-start-rides-out-slow-store")
def test_a_lost_lead_fails_the_slow_start_check_and_leaves_its_process_alive(monkeypatch: pytest.MonkeyPatch) -> None:
    started = getattr(controller, "_started")

    def lost(step: Callable[[], Any], environ: Any, lock: Any, outage: Any) -> Any:
        lock.take.return_value = False
        return started(step, environ, lock, outage)

    monkeypatch.setattr(controller, "_started", lost)
    monkeypatch.setattr(controller, "_lost", lambda: pytest.fail("the check ended its own process"))
    assert controller_slow_start.rides_out() is False
