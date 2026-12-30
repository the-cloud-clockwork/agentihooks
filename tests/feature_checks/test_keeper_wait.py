import pytest

from scripts.scheduler import service as scheduler
from scripts.stream_keeper import service
from scripts.swarm import fresh_proof


@pytest.mark.feature("keeper-wait-fresh-session-proof")
def test_the_registered_check_plays_the_keeper_wait_and_restores_its_boundaries() -> None:
    original = service.Client, service.Keeper.tick, scheduler.ensure_running

    assert fresh_proof.CHECKS["keeper-waits-without-scheduler"]()
    assert (service.Client, service.Keeper.tick, scheduler.ensure_running) == original


@pytest.mark.feature("keeper-wait-fresh-session-proof")
def test_the_check_refuses_a_wait_that_starts_the_scheduler(monkeypatch: pytest.MonkeyPatch) -> None:
    waiting = service.scheduled_wait

    async def starts_scheduler(delay: float, *, start_scheduler: bool = True) -> None:
        await waiting(delay)

    monkeypatch.setattr(service, "scheduled_wait", starts_scheduler)

    assert not fresh_proof.CHECKS["keeper-waits-without-scheduler"]()


@pytest.mark.feature("keeper-wait-fresh-session-proof")
def test_the_check_refuses_looks_without_their_configured_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    async def skips_wait(delay: float, *, start_scheduler: bool = True) -> None:
        pass

    monkeypatch.setattr(service, "scheduled_wait", skips_wait)

    assert not fresh_proof.CHECKS["keeper-waits-without-scheduler"]()
