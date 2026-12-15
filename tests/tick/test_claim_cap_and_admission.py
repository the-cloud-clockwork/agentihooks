"""Direct coverage of place._settle_admission's gate activation, plus common._settle_exit's coordination-port path,
restored from the deleted spawn-step test suite."""

from types import SimpleNamespace
from typing import Any

import pytest

from scripts.swarm.store import AgentRecord
from scripts.tick.adapters.calls import SpawnStoreCalls
from scripts.tick.adapters.fakes import FakeCoordination, FakeInbox, FakeLedger
from scripts.tick.deadline import Deadline
from scripts.tick.steps import common, place

DEADLINE = Deadline(10, lambda: 0)


def test_settle_admission_activates_a_held_reservation(monkeypatch: pytest.MonkeyPatch) -> None:
    activated: list[tuple[Any, ...]] = []
    gate = SimpleNamespace(
        held=lambda slug, task_id: "res-1",
        activate=lambda slug, task_id, reservation: activated.append((slug, task_id, reservation)),
    )
    monkeypatch.setattr(place.tick, "_admission", lambda runtime: gate)
    agent = SimpleNamespace(task="t1")

    assert place._settle_admission("sw", "runtime", agent) is None

    assert activated == [("sw", "t1", "res-1")]


def test_settle_admission_does_nothing_without_a_held_reservation(monkeypatch: pytest.MonkeyPatch) -> None:
    gate = SimpleNamespace(held=lambda slug, task_id: "", activate=lambda *args: pytest.fail("nothing is held"))
    monkeypatch.setattr(place.tick, "_admission", lambda runtime: gate)
    agent = SimpleNamespace(task="t1")

    assert place._settle_admission("sw", "runtime", agent) is None


def test_a_dropped_spawn_claim_releases_through_coordination_and_settles_through_the_inbox() -> None:
    port, inbox = FakeCoordination(), FakeInbox()
    store = SpawnStoreCalls(port, DEADLINE, inbox)
    agent = AgentRecord("eng-1", "eng", "t1", seat="eng-1@sw")

    assert common._drop("sw", store, FakeLedger(), {}, agent) == ""

    seen = [(call.operation, call.args, call.deadline) for call in port.calls]
    assert seen == [
        ("store_read", ("claim_generation", ("sw", "t1"), {}), DEADLINE),
        ("store_write", ("release", ("sw", "t1", "eng-1"), {}), DEADLINE),
        ("store_write", ("drop_agent", ("sw", "eng-1"), {}), DEADLINE),
    ]
    assert [(call.operation, call.args, call.deadline) for call in inbox.calls] == [
        ("settle_exit", ("eng-1", "", "stopped"), DEADLINE)
    ]
