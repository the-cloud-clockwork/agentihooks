"""The hub that runs the loops and answers the claims alone holds back the polls that can wait."""

from collections import Counter
from collections.abc import Callable
from typing import Any, cast

import pytest

from scripts.events.bus import Bus
from scripts.events.config import BusConfig
from scripts.events.envelope import Envelope
from scripts.events.memory import open_bus
from scripts.hub import lease, registry, runner
from scripts.hub.free_hub import FreeHub

pytestmark = pytest.mark.unit

WAITING = ("record-sweep", "preemption")
NAMES = (*WAITING, "readiness")
ALONE_MS = 120_000


class Hub:
    """One hub over a shared bus with three loops, which counts the polls and the events of each."""

    def __init__(self, bus: Bus, clock: Callable[[], int], free: Callable[[], bool] | None, holder: str = "a") -> None:
        self.polls: Counter[str] = Counter()
        self.handled: list[str] = []

        def reactor(name: str) -> registry.Reactor:
            def poll(_: Callable[[], bool]) -> None:
                self.polls[name] += 1

            def handle(event: Envelope) -> None:
                self.handled.append(event.id)

            return registry.Reactor(name, f"swarm.*.{name}.requested", handle, singleton=True, poll=poll)

        reactors = registry.Registry([reactor(name) for name in NAMES])
        self.runner = runner.HubRunner(bus, reactors, holder, clock=clock, free=free)

    def polled(self) -> dict[str, int]:
        self.polls.clear()
        self.runner.run_once(timeout_ms=0)
        return {name: self.polls[name] for name in NAMES}


HELD = {"record-sweep": 0, "preemption": 0, "readiness": 1}
ALL = dict.fromkeys(NAMES, 1)


@pytest.fixture
def now() -> list[int]:
    return [1_000]


@pytest.fixture
def bus() -> Bus:
    return cast(Bus, open_bus(BusConfig()))


@pytest.mark.feature("lone-hub-holds-back-polls")
def test_a_lone_hub_holds_back_the_polls_that_can_wait_until_another_hub_answers_the_claims(
    bus: Bus, now: list[int]
) -> None:
    free = [False]
    hub = Hub(bus, lambda: now[0], lambda: free[0])

    assert hub.polled() == HELD
    free[0] = True
    assert hub.polled() == ALL


@pytest.mark.feature("lone-hub-holds-back-polls")
def test_a_hub_that_stays_alone_holds_them_back_for_two_minutes_from_when_it_took_the_loops(
    bus: Bus, now: list[int]
) -> None:
    other = Hub(bus, lambda: now[0], None, "other")
    other.runner.run_once(timeout_ms=0)
    hub = Hub(bus, lambda: now[0], lambda: False)
    assert hub.polled() == dict.fromkeys(NAMES, 0)
    now[0] += ALONE_MS

    assert hub.polled() == HELD
    now[0] += ALONE_MS - 1
    assert hub.polled() == HELD
    now[0] += 1
    assert hub.polled() == ALL


@pytest.mark.feature("lone-hub-holds-back-polls")
def test_a_held_back_loop_keeps_its_lease_and_handles_its_events(bus: Bus, now: list[int]) -> None:
    hub = Hub(bus, lambda: now[0], lambda: False)
    event = Envelope("e1", "record-sweep.requested", "s", "task", "t1", 1, 0, "a", {})
    bus.events.publish("swarm.s.record-sweep.requested", event)

    assert hub.polled() == HELD
    assert hub.handled == ["e1"]
    held = lease.read(bus.state(lease.BUCKET), "reactor.record-sweep")
    assert held is not None and held.holder == "a"


@pytest.mark.feature("lone-hub-holds-back-polls")
def test_a_hub_that_no_other_can_relieve_polls_every_loop_at_once(bus: Bus, now: list[int]) -> None:
    assert Hub(bus, lambda: now[0], None).polled() == ALL


@pytest.mark.feature("lone-hub-holds-back-polls")
def test_a_running_hub_learns_from_the_claims_lease_when_another_hub_answers(monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.hub.test_free_hub import Silent
    from tests.hub.test_runner import HeldInterval, Stop

    opened = open_bus(BusConfig())
    polls: list[str] = []
    seen: list[list[str]] = []
    reactors = [
        registry.Reactor(name, f"swarm.*.{name}.requested", lambda _: None, singleton=True, poll=poll)
        for name, poll in ((name, lambda _, name=name: polls.append(name)) for name in WAITING)
    ]
    run_once = runner.HubRunner.run_once

    def settle() -> None:
        for each in HeldInterval.built:
            if each.every == 5.0:
                each.callback()

    def two_rounds(hub: runner.HubRunner) -> None:
        for joins in (False, True):
            if joins:
                FreeHub(opened, "hub-1", runner.LEASE_TTL_MS).settle(False)
                settle()
            run_once(hub, timeout_ms=0)
            seen.append([*polls])
        raise Stop

    HeldInterval.built = []
    monkeypatch.setenv("AGENTIHOOKS_BUS", "nats")
    monkeypatch.setenv("AGENTIHOOKS_DEPLOYMENT", "local")
    monkeypatch.setenv("HOSTNAME", "hub-0")
    monkeypatch.delenv("LEDGER_URL", raising=False)
    monkeypatch.setattr(runner, "open_bus", lambda config: opened)
    monkeypatch.setattr(runner, "Admission", lambda source: cast(Any, Silent()))
    monkeypatch.setattr(runner.readiness, "Source", object)
    monkeypatch.setattr(runner.registry, "configured", lambda bus, source=None: registry.Registry(reactors))
    monkeypatch.setattr(runner.lab_records, "provision", lambda bus, replicas: None)
    monkeypatch.setattr(runner, "Interval", HeldInterval)
    monkeypatch.setattr(runner.HubRunner, "run_once", two_rounds)
    with pytest.raises(Stop):
        runner.main(["run"])

    assert seen == [[], [*WAITING]]


@pytest.mark.feature("lone-hub-holds-back-polls")
def test_a_clock_set_back_holds_no_poll_back(bus: Bus, now: list[int]) -> None:
    now[0] = 3_600_000
    hub = Hub(bus, lambda: now[0], lambda: False)
    assert hub.polled() == HELD
    now[0] -= 60_000

    assert hub.polled() == ALL
