import json
import re
from collections.abc import Sequence
from dataclasses import replace
from typing import Any

import pytest

from scripts.ci_lab import lease_api, leases, pass_times, queue, requirements
from scripts.ci_lab.units import Unit
from tests.ci_lab.test_lease_api import Clock, Signer
from tests.store_double import StoreDouble

GIB = 1024**3
PROMOTION = 3
TYPE_GATE = "type-gate/hold-the-strict-type-checker-s-errors-per-file-to-the-base-baseline"


class Lab:
    """A lease API over the store double and the lines it printed for the calls it answered."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
        self.capsys, self.clock, self.seconds = capsys, Clock(), 0.0
        self.jobs = queue.Queue(StoreDouble())
        self.leases = leases.Leases(self.jobs, ttl_ms=500, clock=self.clock, sleep=self.clock.sleep, poll_ms=50)
        monkeypatch.setattr(pass_times, "clock", lambda: self.seconds)

    def add(self, *units: Unit) -> None:
        self.jobs.enqueue(units, "h1", {"wide": queue.Requirement(slots=9)}, rank=PROMOTION)

    def ask(self, slots: int = 3, free: int = 4 * GIB, wait_ms: int = 0) -> list[dict[str, Any]]:
        body = {"worker": "w1", "free_slots": slots, "capabilities": [], "wait_ms": wait_ms}
        raw = json.dumps({**body, "free_memory_bytes": free, "memory_bytes": 4 * GIB}).encode()
        status, reply = lease_api.respond(self.leases, Signer(), "POST", "/lease", raw)
        assert status == 200
        return reply["leases"]

    def line(self) -> str:
        [line] = [row for row in self.capsys.readouterr().err.splitlines() if row.startswith("lease call of ")]
        return re.sub(r"[0-9.]+ s on the processor", "N s on the processor", line)


@pytest.fixture
def lab(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> Lab:
    return Lab(monkeypatch, capsys)


def small(*keys: str) -> Sequence[Unit]:
    return [Unit(kind="test", key=key, members=(f"tests/{key}.py::t",)) for key in keys]


def heavy(key: str) -> Unit:
    return Unit(kind="mutant", key=key, members=(f"scripts/{key}.py",))


def solo(key: str) -> Unit:
    return Unit(kind="static", key=key, members=(TYPE_GATE,))


@pytest.mark.feature("lab-lease-call-line")
def test_a_call_names_what_was_asked_and_granted(lab: Lab) -> None:
    lab.add(*small("a", "b", "c"))
    assert len(lab.ask(slots=2)) == 2
    assert lab.line() == (
        "lease call of 'w1' took 0.0 s, N s on the processor: no step named; "
        "walks 1, past 2 units, left out none, ended on full slots; "
        "asked with 2 slots, 4096 MiB and 0 ms to wait, granted 2: 2 promotion test at 1024 MiB"
    )


@pytest.mark.feature("lab-lease-call-line")
def test_a_walk_to_the_end_counts_why_it_left_units_out(lab: Lab) -> None:
    lab.add(solo("t1"))
    assert len(lab.ask(slots=1)) == 1
    lab.line()
    lab.add(heavy("m1"), heavy("m2"), solo("t2"), *small("wide"))
    lab.leases.room.keep("w2", lab.clock())
    assert lab.ask(free=GIB) == []
    assert "walks 1, past 4 units, left out memory 3, unfit 1, ended on the end of the list;" in lab.line()
    assert lab.ask() == []
    assert "past 4 units, left out refused 2, solo 1, unfit 1, ended on the end of the list;" in lab.line()


@pytest.mark.feature("lab-lease-call-line")
def test_a_walk_that_keeps_room_says_so(lab: Lab) -> None:
    lab.add(heavy("m1"), *small("a"))
    assert lab.ask(free=2 * GIB) == []
    assert "walks 1, past 1 units, left out room 1, ended on room for a large unit;" in lab.line()


@pytest.mark.feature("lab-lease-call-line")
def test_every_walk_that_keeps_room_is_counted(lab: Lab) -> None:
    lab.add(heavy("m1"), *small("a"))
    assert lab.ask(free=2 * GIB, wait_ms=100) == []
    assert "walks 3, past 3 units, left out room 3, ended on room for a large unit;" in lab.line()


@pytest.mark.feature("lab-lease-call-line")
def test_a_grant_names_the_class_the_job_and_the_charge(lab: Lab) -> None:
    lab.jobs.enqueue([solo("t1")], "h2", {}, rank=PROMOTION - 2)
    lab.add(*small("a"))
    assert len(lab.ask(slots=2)) == 2
    charge = requirements.memory_for("static", (TYPE_GATE,)) // 1024**2
    named = f"granted 2: 1 promotion test at 1024 MiB, 1 pull_request static/type-gate at {charge} MiB"
    assert lab.line().endswith(named)


@pytest.mark.feature("lab-lease-call-line")
def test_a_call_that_waited_counts_its_walks(lab: Lab) -> None:
    assert lab.ask(wait_ms=100) == []
    assert "walks 3, past 0 units, left out none, ended on the end of the list;" in lab.line()


@pytest.mark.feature("lab-lease-call-line")
def test_a_walk_past_its_deadline_says_so(lab: Lab, monkeypatch: pytest.MonkeyPatch) -> None:
    lab.add(*small("a"))
    waiting = lab.jobs.waiting

    def late() -> Any:
        lab.clock.now += 200
        return waiting()

    monkeypatch.setattr(lab.jobs, "waiting", late)
    assert lab.ask(wait_ms=100) == []
    assert "walks 1, past 0 units, left out none, ended on the deadline;" in lab.line()


@pytest.mark.feature("lab-lease-call-line")
def test_a_call_names_its_wait_for_the_turn_of_the_queue(lab: Lab, monkeypatch: pytest.MonkeyPatch) -> None:
    class Turn:
        """A turn another writer holds for two seconds each time it is asked for."""

        def __enter__(self) -> None:
            lab.seconds += 2.0

        def __exit__(self, *_: object) -> None:
            pass

    lab.add(*small("a"))
    claim = lab.jobs._claim  # pyright: ignore[reportPrivateUsage]
    monkeypatch.setattr(lab.jobs, "_claim", replace(claim, turn=Turn()))
    assert len(lab.ask()) == 1
    assert "took 2.0 s, N s on the processor: claim 2.0 s in 1, turn 2.0 s in 1;" in lab.line()


@pytest.mark.feature("lab-lease-call-line")
def test_a_call_that_raises_prints_its_line_and_still_raises(lab: Lab, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken() -> None:
        raise ConnectionError("the store is gone")

    monkeypatch.setattr(lab.jobs, "waiting", broken)
    with pytest.raises(ConnectionError):
        lab.ask()
    assert "ended on ConnectionError;" in lab.line()


@pytest.mark.feature("lab-lease-call-line")
def test_a_call_that_raises_after_a_claim_still_counts_the_grant(lab: Lab, monkeypatch: pytest.MonkeyPatch) -> None:
    lab.add(*small("a"))

    def broken(worker: str, busy: bool) -> None:
        raise ConnectionError("the cluster is gone")

    monkeypatch.setattr(lab.leases, "pods", broken)
    with pytest.raises(ConnectionError):
        lab.ask(slots=1)
    assert lab.line().endswith("granted 1: 1 promotion test at 1024 MiB")
