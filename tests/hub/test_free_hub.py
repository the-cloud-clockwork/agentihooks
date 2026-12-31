"""The hub without the loops answers the claims, so no loop of the hub that holds them slows an answer."""

import json
from collections.abc import Iterator
from typing import Any, cast

import pytest

from scripts.events.bus import SERVE_WAITED_MS, Bus, PayloadTooLarge
from scripts.events.config import BusConfig
from scripts.events.memory import open_bus
from scripts.hive import account_slots
from scripts.hub import lease, registry, runner, slots

TTL_MS = 15_000
CLAIM = {"op": "admit", "hive": "one", "task": "t1"}


class Clock:
    def __init__(self) -> None:
        self.now = 100_000

    def __call__(self) -> int:
        return self.now


class Admitter:
    """Stands for the admission of one hub: keeps each claim it answers and how long that claim had waited."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.waits: list[int] = []

    def admit(self, slug: str, request: dict[str, Any]) -> dict[str, str]:
        self.waits.append(SERVE_WAITED_MS.get())
        return {"name": self.name, "swarm": slug, "task": request["task"]}

    def unsent(self, slug: str, request: dict[str, Any], reason: str) -> dict[str, str]:
        return {"held": f"{self.name} {slug} {request['task']}: {reason}"}


class Hub:
    """One hub pod: its admission, its loops and its place in the lease, answering on the shared bus."""

    def __init__(self, bus: Bus, name: str, clock: Clock) -> None:
        from scripts.hub.free_hub import FreeHub

        self.bus, self.admitter = bus, Admitter(name)
        self.free = FreeHub(bus, name, TTL_MS, clock)
        loop = registry.Reactor("timers", "swarm.*.deadline.*", lambda _: None, singleton=True)
        self.loops = runner.HubRunner(bus, registry.Registry([loop]), name, clock=clock, lease_ttl_ms=TTL_MS)
        slots.serve(bus, clock=clock, admitter=cast(Any, self.admitter), free=self.free)

    def settle(self) -> None:
        self.free.settle(self.loops.at_work)


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def bus() -> Iterator[Bus]:
    opened = cast(Bus, open_bus(BusConfig(scoped=True)))
    yield opened
    opened.close()


@pytest.fixture
def hubs(bus: Bus, clock: Clock) -> tuple[Hub, Hub]:
    """The hub that holds the loops, which hears every claim first on this bus, and the one that holds none."""
    busy, free = Hub(bus, "busy", clock), Hub(bus, "free", clock)
    busy.loops.run_once()
    for hub in (free, busy):
        hub.settle()
    return busy, free


def claimed(bus: Bus, request: dict[str, Any] | None = None) -> Any:
    return account_slots.asker(bus.for_swarm("rig"), "rig", "one")(request or CLAIM)


@pytest.mark.feature("hub-without-loops-answers-claims")
def test_a_claim_that_reaches_the_hub_with_the_loops_is_answered_by_the_one_without(
    bus: Bus, hubs: tuple[Hub, Hub]
) -> None:
    busy, free = hubs

    assert claimed(bus) == {"name": "free", "swarm": "rig", "task": "t1"}
    assert (len(busy.admitter.waits), len(free.admitter.waits)) == (0, 1)


@pytest.mark.feature("hub-without-loops-answers-claims")
def test_the_free_hub_counts_the_wait_from_the_arrival_at_the_first_hub(
    hubs: tuple[Hub, Hub], clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    busy, free = hubs
    request = busy.bus.request  # pyright: ignore[reportAttributeAccessIssue, reportUnknownMemberType, reportUnknownVariableType]

    def slow(*sent: Any) -> bytes:
        clock.now += 300
        return cast(bytes, request(*sent))

    monkeypatch.setattr(busy.bus, "request", slow)
    token = SERVE_WAITED_MS.set(1_200)
    try:
        busy.free.passed("slots.rig.one", json.dumps(CLAIM).encode())
    finally:
        SERVE_WAITED_MS.reset(token)

    assert free.admitter.waits == [1_500]


@pytest.mark.feature("hub-without-loops-answers-claims")
def test_a_claim_its_hive_no_longer_waits_for_is_granted_to_nobody(
    bus: Bus, hubs: tuple[Hub, Hub], clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    busy, free = hubs
    request = busy.bus.request  # pyright: ignore[reportAttributeAccessIssue, reportUnknownMemberType, reportUnknownVariableType]

    def late(*sent: Any) -> bytes:
        clock.now += account_slots.REQUEST_TIMEOUT_MS
        return cast(bytes, request(*sent))

    monkeypatch.setattr(busy.bus, "request", late)
    with pytest.raises(RuntimeError, match="^dropped a claim on 'slots.rig.one', handed over after 10000 ms$"):
        busy.free.passed("slots.rig.one", json.dumps(CLAIM).encode())

    assert (busy.admitter.waits, free.admitter.waits) == ([], [])


@pytest.mark.feature("hub-without-loops-answers-claims")
def test_a_hub_alone_with_the_loops_answers_the_claims_itself(bus: Bus, clock: Clock) -> None:
    alone = Hub(bus, "alone", clock)
    alone.settle()
    alone.loops.run_once()
    alone.settle()

    assert claimed(bus)["name"] == "alone"


@pytest.mark.feature("hub-without-loops-answers-claims")
def test_a_free_hub_that_is_gone_leaves_the_claim_to_the_hub_with_the_loops(bus: Bus, clock: Clock) -> None:
    busy = Hub(bus, "busy", clock)
    busy.loops.run_once()
    lease.Lease(bus.state(lease.BUCKET), "claims", "gone", TTL_MS, clock).acquire()
    busy.settle()

    assert claimed(bus)["name"] == "busy"
    assert len(busy.admitter.waits) == 1


@pytest.mark.feature("hub-without-loops-answers-claims")
def test_a_free_hub_whose_lease_ran_out_is_handed_no_claim(bus: Bus, hubs: tuple[Hub, Hub], clock: Clock) -> None:
    clock.now += TTL_MS

    assert claimed(bus)["name"] == "busy"


@pytest.mark.feature("hub-without-loops-answers-claims")
def test_a_free_hub_that_stays_silent_never_makes_a_second_hub_answer_the_claim(
    hubs: tuple[Hub, Hub], monkeypatch: pytest.MonkeyPatch
) -> None:
    busy, _ = hubs

    def silent(*_: Any) -> bytes:
        raise TimeoutError("request timed out")

    monkeypatch.setattr(busy.bus, "request", silent)
    with pytest.raises(TimeoutError, match="^request timed out$"):
        busy.free.passed("slots.rig.one", json.dumps(CLAIM).encode())

    assert busy.admitter.waits == []


@pytest.mark.parametrize("data", [b"no json", b"[]", b'{"op": "heartbeat", "hive": "one"}', b'{"hive": "one"}'])
@pytest.mark.feature("hub-without-loops-answers-claims")
def test_only_a_claim_is_handed_over(hubs: tuple[Hub, Hub], data: bytes) -> None:
    busy, free = hubs

    assert busy.free.passed("slots.rig.one", data) is None
    assert free.admitter.waits == []


@pytest.mark.feature("hub-without-loops-answers-claims")
def test_the_free_hub_judges_the_hive_by_the_subject_the_claim_came_on(bus: Bus, hubs: tuple[Hub, Hub]) -> None:
    with pytest.raises(account_slots.Unavailable, match="the sending credential is bound to hive 'one'"):
        claimed(bus, {**CLAIM, "hive": "two"})

    assert [hub.admitter.waits for hub in hubs] == [[], []]


@pytest.mark.feature("hub-without-loops-answers-claims")
def test_the_free_hub_takes_back_a_claim_whose_answer_is_too_large(
    bus: Bus, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    served: list[Any] = []
    monkeypatch.setattr(bus, "serve", lambda *_, **options: served.append(options["refusal"]))
    Hub(bus, "free", clock)
    sent = {"subject": "slots.rig.one", "request": json.dumps(CLAIM), "arrived_ms": clock.now}

    answer = served[-1]("_INBOX.hub-claims.free", json.dumps(sent).encode(), PayloadTooLarge("too large"))

    assert json.loads(answer) == {"ok": True, "result": {"held": "free rig t1: too large"}}


@pytest.mark.feature("hub-without-loops-answers-claims")
def test_the_lease_goes_to_the_other_hub_when_its_holder_takes_the_loops(bus: Bus, clock: Clock) -> None:
    first, second = Hub(bus, "first", clock), Hub(bus, "second", clock)

    def holder() -> str:
        found = lease.read(bus.state(lease.BUCKET), "claims")
        assert found is not None
        return found.holder if found.expires_ms > clock.now else ""

    first.settle()
    second.settle()
    assert holder() == "first"
    first.loops.run_once()
    first.settle()
    assert holder() == ""
    second.settle()
    assert holder() == "second"
    clock.now += TTL_MS
    assert holder() == ""


@pytest.mark.feature("hub-without-loops-answers-claims")
def test_a_failed_settle_leaves_a_line_and_the_next_one_still_runs(
    hubs: tuple[Hub, Hub], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    busy, _ = hubs
    seen: list[bool] = []

    def settle(at_work: bool) -> None:
        seen.append(at_work)
        raise TimeoutError("the bus did not answer")

    monkeypatch.setattr(busy.free, "settle", settle)
    runner._settle_claims(busy.loops, busy.free)
    runner._settle_claims(busy.loops, busy.free)

    assert seen == [True, True]
    assert capsys.readouterr().err.count("hub: the free hub is not known") == 2


@pytest.mark.feature("hub-without-loops-answers-claims")
def test_a_running_hub_settles_every_five_seconds_who_answers_the_claims(monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.hub.test_runner import HeldInterval, Stop

    opened = open_bus(BusConfig())
    holders: list[str] = []

    def run_once(_: runner.HubRunner) -> None:
        for each in HeldInterval.built:
            if each.every == 5.0:
                each.callback()
        found = lease.read(opened.state(lease.BUCKET), "claims")
        holders.append(found.holder if found else "")
        raise Stop

    HeldInterval.built = []
    monkeypatch.setenv("AGENTIHOOKS_BUS", "nats")
    monkeypatch.setenv("AGENTIHOOKS_DEPLOYMENT", "local")
    monkeypatch.setenv("HOSTNAME", "hub-0")
    monkeypatch.delenv("LEDGER_URL", raising=False)
    monkeypatch.setattr(runner, "open_bus", lambda config: opened)
    monkeypatch.setattr(runner, "Admission", lambda source: cast(Any, Silent()))
    monkeypatch.setattr(runner.readiness, "Source", object)
    monkeypatch.setattr(runner.registry, "configured", lambda bus, source=None: registry.Registry([]))
    monkeypatch.setattr(runner.lab_records, "provision", lambda bus, replicas: None)
    monkeypatch.setattr(runner, "Interval", HeldInterval)
    monkeypatch.setattr(runner.HubRunner, "run_once", run_once)
    with pytest.raises(Stop):
        runner.main(["run"])

    assert holders == ["hub-0"]
    assert [each.events for each in HeldInterval.built if each.every == 5.0] == [["start", "close"]] * 2


class Silent(Admitter):
    """An admission that reads and counts nothing at the start of a hub."""

    seats: Any = None

    def __init__(self) -> None:
        super().__init__("hub-0")
        self.copy_times: dict[str, tuple[int, int]] = {}

    def copy(self) -> None: ...

    def count_waiting(self) -> None: ...
