"""The loops of a hub give way while the hub answers a claim itself."""

import json
import threading
import time
from collections.abc import Callable
from typing import Any, cast

import pytest

from scripts.events.bus import Bus
from scripts.events.config import BusConfig
from scripts.events.memory import open_bus
from scripts.hub import admission, claims_first, registry, runner, slots
from scripts.hub.claims_first import ClaimsFirst

pytestmark = pytest.mark.unit

WAIT_S = 10.0
SOON_S = 0.3


@pytest.fixture(autouse=True)
def fresh_claims(monkeypatch: pytest.MonkeyPatch) -> ClaimsFirst:
    """No claim of an earlier test in this process decides whose turn it is."""
    claims = ClaimsFirst()
    for module in (admission, runner, slots):
        monkeypatch.setattr(module, "CLAIMS", claims)
    return claims


class Admitting:
    """An admission that stays under way until the test lets it end."""

    def __init__(self) -> None:
        self.entered, self.ends = threading.Event(), threading.Event()

    def admit(self, _slug: str, _request: dict[str, Any]) -> dict[str, Any]:
        self.entered.set()
        assert self.ends.wait(WAIT_S)
        return {"name": "eng@rig-0001"}

    def launched(self, slug: str, request: dict[str, Any]) -> dict[str, Any]:
        return self.admit(slug, request)


class Lone:
    """A hub with one loop, whose poll takes two steps with a lease check between them."""

    def __init__(self) -> None:
        self.bus = cast(Any, open_bus(BusConfig()))
        self.admission = Admitting()
        slots.serve(self.bus, admitter=cast(Any, self.admission))
        self.steps: list[str] = []
        self.first, self.second = threading.Event(), threading.Event()
        self.between: Callable[[], None] = lambda: None
        loop = registry.Reactor(
            "readiness", "swarm.*.readiness.requested", lambda _: None, singleton=True, poll=self.poll
        )
        self.runner = runner.HubRunner(cast(Bus, self.bus), registry.Registry([loop]), "a")
        self.threads: list[threading.Thread] = []

    def poll(self, guard: Callable[[], bool]) -> None:
        self.first.set()
        self.between()
        if guard():
            self.second.set()

    def beside(self, work: Callable[[], object]) -> None:
        thread = threading.Thread(target=work, daemon=True)
        self.threads.append(thread)
        thread.start()

    def ask(self, op: str = "admit") -> None:
        self.beside(lambda: self.bus.request("slots.rig.m1", json.dumps({"op": op, "hive": "m1"}).encode(), 10_000))
        assert self.admission.entered.wait(WAIT_S)

    def round(self) -> None:
        self.beside(lambda: self.runner.run_once(timeout_ms=0))

    def end(self) -> None:
        self.admission.ends.set()
        for thread in self.threads:
            thread.join(WAIT_S)
            assert not thread.is_alive()


@pytest.mark.feature("hub-loops-give-way-to-a-claim")
def test_a_loop_starts_no_round_while_its_hub_answers_a_claim_and_starts_once_it_answered() -> None:
    hub = Lone()
    hub.ask()
    hub.round()

    assert not hub.first.wait(SOON_S)
    hub.admission.ends.set()
    assert hub.first.wait(WAIT_S)
    hub.end()


@pytest.mark.feature("hub-loops-give-way-to-a-claim")
def test_a_loop_already_at_work_gives_way_at_its_next_lease_check() -> None:
    hub = Lone()
    hub.between = hub.ask
    hub.round()

    assert hub.first.wait(WAIT_S)
    assert not hub.second.wait(SOON_S)
    hub.admission.ends.set()
    assert hub.second.wait(WAIT_S)
    hub.end()


@pytest.mark.feature("hub-loops-give-way-to-a-claim")
def test_a_claim_that_never_ends_holds_a_lease_check_only_for_a_bounded_time(monkeypatch: pytest.MonkeyPatch) -> None:
    assert claims_first.GIVE_WAY_S * 1000 < runner.LEASE_TTL_MS
    monkeypatch.setattr(claims_first, "GIVE_WAY_S", 0.05)
    hub = Lone()
    hub.ask()
    hub.round()

    assert hub.second.wait(WAIT_S)
    hub.end()


@pytest.mark.feature("hub-loops-give-way-to-a-claim")
def test_a_request_that_is_no_claim_holds_no_loop() -> None:
    hub = Lone()
    hub.ask("launched")
    hub.round()

    assert hub.second.wait(WAIT_S)
    hub.end()


@pytest.mark.feature("hub-loops-give-way-to-a-claim")
@pytest.mark.wall_clock
def test_a_claim_that_fails_lets_the_loops_go_on() -> None:
    hub = Lone()

    def fails(_slug: str, _request: dict[str, Any]) -> dict[str, Any]:
        raise RuntimeError("the store is gone")

    cast(Any, hub.admission).admit = fails
    answer = json.loads(hub.bus.request("slots.rig.m1", json.dumps({"op": "admit", "hive": "m1"}).encode(), 10_000))

    assert answer == {"ok": False, "error": "the store is gone"}
    began = time.monotonic()
    hub.round()
    assert hub.second.wait(WAIT_S)
    assert time.monotonic() - began < claims_first.GIVE_WAY_S / 2
    hub.end()


@pytest.mark.feature("hub-loops-give-way-to-a-claim")
def test_the_copy_of_every_ledger_gives_way_before_each_swarm() -> None:
    from types import SimpleNamespace

    hub = Lone()
    copier = admission.Admission(source=cast(Any, SimpleNamespace(slugs=lambda: ["rig"])))
    copied = threading.Event()
    cast(Any, copier)._copied = lambda _: copied.set()
    hub.ask()
    hub.beside(copier.copy)

    assert not copied.wait(SOON_S)
    hub.admission.ends.set()
    assert copied.wait(WAIT_S)
    hub.end()


@pytest.mark.feature("hub-loops-give-way-to-a-claim")
def test_the_loops_run_as_long_as_they_gave_way_before_the_next_claim_holds_them(
    monkeypatch: pytest.MonkeyPatch, fresh_claims: ClaimsFirst
) -> None:
    now = [100.0]
    waits: list[float] = []

    def waited(seconds: float) -> None:
        waits.append(seconds)
        now[0] += seconds

    monkeypatch.setattr(claims_first.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(fresh_claims._changed, "wait", waited)
    with fresh_claims.answering():
        now[0] += 3
    with fresh_claims.answering():
        fresh_claims.give_way()
        assert waits == []
        now[0] += 3
        fresh_claims.give_way()
        assert waits == [claims_first.GIVE_WAY_S]
        fresh_claims.give_way()
        assert waits == [claims_first.GIVE_WAY_S]


@pytest.mark.feature("hub-loops-give-way-to-a-claim")
@pytest.mark.wall_clock
def test_a_hub_told_to_stop_ends_the_wait_of_its_loop() -> None:
    hub = Lone()
    hub.between = hub.ask
    hub.round()
    assert hub.first.wait(WAIT_S)
    assert hub.admission.entered.wait(WAIT_S)

    began = time.monotonic()
    hub.runner.stop()
    hub.threads[0].join(WAIT_S)

    assert time.monotonic() - began < claims_first.GIVE_WAY_S / 2
    assert not hub.threads[0].is_alive()
    assert not hub.second.is_set()
    hub.end()
