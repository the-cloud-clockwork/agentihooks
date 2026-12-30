"""A hub that is stopping takes no claims lease and gives its own back, so the fresh hub of a roll reads no hub as free
of loops."""

from collections.abc import Callable
from typing import Any, cast

import pytest

from scripts.events.bus import Bus
from scripts.events.config import BusConfig
from scripts.events.memory import open_bus
from scripts.hub import lease, registry, runner
from scripts.hub.free_hub import FreeHub
from tests.hub.test_free_hub import Clock, Silent
from tests.hub.test_lone_hub_polls import HELD, NAMES, Hub
from tests.hub.test_runner import HeldInterval, Stop

pytestmark = pytest.mark.unit

TTL_MS = 15_000


def _loops() -> list[registry.Reactor]:
    return [registry.Reactor(name, f"swarm.*.{name}.requested", lambda _: None, singleton=True) for name in NAMES]


def _tick() -> None:
    """Fire the keeper and the settler of the hub once, as their interval of LEASE_RENEW_S seconds does."""
    due = [each for each in HeldInterval.built if each.every == runner.LEASE_RENEW_S]
    assert len(due) == 2
    for each in due:
        each.callback()


def _claims(bus: Bus) -> lease.LeaseState | None:
    return lease.read(bus.state(lease.BUCKET), "claims")


def _run(
    monkeypatch: pytest.MonkeyPatch,
    opened: Bus,
    loops: list[registry.Reactor],
    rounds: Callable[[runner.HubRunner], None],
    stop: Callable[[runner.HubRunner], None] = runner.HubRunner.stop,
) -> list[lease.LeaseState | None]:
    """Run the hub's main as hub-0 until ROUNDS raises Stop, and put the hub's own round and stop back afterwards; the
    lease `claims` as it stands when the bus would be closed, which stays open for the next hub."""
    at_close: list[lease.LeaseState | None] = []
    HeldInterval.built = []
    monkeypatch.setattr(opened, "close", lambda: at_close.append(_claims(opened)))
    with monkeypatch.context() as patch:
        patch.setenv("AGENTIHOOKS_BUS", "nats")
        patch.setenv("AGENTIHOOKS_DEPLOYMENT", "local")
        patch.setenv("HOSTNAME", "hub-0")
        patch.delenv("LEDGER_URL", raising=False)
        patch.setattr(runner, "open_bus", lambda config: opened)
        patch.setattr(runner, "Admission", lambda source: cast(Any, Silent()))
        patch.setattr(runner.readiness, "Source", object)
        patch.setattr(runner.registry, "configured", lambda bus, source=None: registry.Registry(loops))
        patch.setattr(runner.lab_records, "provision", lambda bus, replicas: None)
        patch.setattr(runner, "Interval", HeldInterval)
        patch.setattr(runner.HubRunner, "run_once", rounds)
        patch.setattr(runner.HubRunner, "stop", stop)
        with pytest.raises(Stop):
            runner.main(["run"])
    return at_close


def _stopped_with_the_loops(monkeypatch: pytest.MonkeyPatch, opened: Bus) -> list[lease.LeaseState | None]:
    """Hub-0 takes the loops and is stopped; its settler ticks once more while it stops, as a five second interval
    does in the seconds the loops take to end."""
    run_once, stop = runner.HubRunner.run_once, runner.HubRunner.stop

    def a_round(hub: runner.HubRunner) -> None:
        run_once(hub, timeout_ms=0)
        _tick()
        raise Stop

    def stop_then_tick(hub: runner.HubRunner) -> None:
        stop(hub)
        _tick()

    return _run(monkeypatch, opened, _loops(), a_round, stop_then_tick)


@pytest.fixture
def bus() -> Bus:
    return cast(Bus, open_bus(BusConfig()))


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.mark.feature("stopping-hub-takes-no-claims-lease")
def test_a_hub_that_is_stopping_takes_no_claims_lease(monkeypatch: pytest.MonkeyPatch, bus: Bus) -> None:
    at_close = _stopped_with_the_loops(monkeypatch, bus)

    assert [found is None or not found.expires_ms for found in at_close] == [True]


@pytest.mark.feature("stopping-hub-takes-no-claims-lease")
def test_the_fresh_hub_of_a_roll_holds_its_sweeps_back_after_the_old_hub_stopped(
    monkeypatch: pytest.MonkeyPatch, bus: Bus
) -> None:
    _stopped_with_the_loops(monkeypatch, bus)
    fresh = FreeHub(bus, "hub-1", runner.LEASE_TTL_MS)
    hub = Hub(bus, lease.wall_ms, lambda: fresh.known, "hub-1")

    fresh.settle(False)
    hub.runner.run_once(timeout_ms=0)
    fresh.settle(True)

    assert not fresh.known
    assert hub.polled() == HELD


@pytest.mark.feature("stopping-hub-takes-no-claims-lease")
def test_a_free_hub_that_stops_gives_the_claims_lease_back_before_the_bus_is_closed(
    monkeypatch: pytest.MonkeyPatch, bus: Bus
) -> None:
    held: list[lease.LeaseState | None] = []

    def settle_then_stop(_: runner.HubRunner) -> None:
        _tick()
        held.append(_claims(bus))
        raise Stop

    at_close = _run(monkeypatch, bus, [], settle_then_stop)

    assert [found is not None and found.holder == "hub-0" and found.expires_ms > 0 for found in held] == [True]
    assert at_close == [lease.LeaseState("hub-0", 0)]


@pytest.mark.feature("stopping-hub-takes-no-claims-lease")
def test_the_hub_at_work_learns_at_its_next_settle_that_the_free_hub_left(bus: Bus, clock: Clock) -> None:
    free, busy = FreeHub(bus, "free", TTL_MS, clock), FreeHub(bus, "busy", TTL_MS, clock)
    free.settle(False)
    busy.settle(True)
    assert busy.known

    free.leave()
    busy.settle(True)

    assert not busy.known
    assert _claims(bus) == lease.LeaseState("free", 0)


class Broken:
    """A settler whose close raises what its callback left behind."""

    def close(self) -> None:
        raise ValueError("the settler ended on an error")


@pytest.mark.feature("stopping-hub-takes-no-claims-lease")
def test_a_settler_that_ends_on_an_error_still_lets_the_hub_give_the_lease_back(
    bus: Bus, clock: Clock, capsys: pytest.CaptureFixture[str]
) -> None:
    free = FreeHub(bus, "free", TTL_MS, clock)
    free.settle(False)

    runner._leave_claims(cast(Any, Broken()), free)

    assert _claims(bus) == lease.LeaseState("free", 0)
    assert capsys.readouterr().err.count("hub: the lease claims is not given back") == 1


@pytest.mark.feature("stopping-hub-takes-no-claims-lease")
def test_a_hub_at_work_says_once_who_answers_the_claims_and_again_when_that_changes(
    bus: Bus, clock: Clock, capsys: pytest.CaptureFixture[str]
) -> None:
    free, busy = FreeHub(bus, "free", TTL_MS, clock), FreeHub(bus, "busy", TTL_MS, clock)

    busy.settle(True)
    busy.settle(True)
    free.settle(False)
    busy.settle(True)
    busy.settle(True)
    clock.now += TTL_MS
    busy.settle(True)

    said = [line for line in capsys.readouterr().err.splitlines() if "answers the claims" in line]
    assert said == [
        "hub: no other hub answers the claims, busy answers them itself",
        "hub: free answers the claims, its lease runs 15000 ms more",
        "hub: no other hub answers the claims, busy answers them itself",
    ]
