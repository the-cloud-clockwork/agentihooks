"""A launch slot is reserved, acknowledged and released the same in memory, by the double, and on NATS records, by the
step."""

import json
import random
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from scripts.hive import registry
from scripts.routing import reservation
from scripts.routing.reservation import LaunchSlots, SlotReading
from scripts.swarm.keyspace import ROOT
from tests.events.nats_server import running
from tests.inbox.records_backend import hold, opened

SLOTS = ("codex:a-b", "codex:a_b", "claude:one")
FILES = ("tests/routing/test_global_reservation.py", "tests/routing/test_aggregate.py")


@pytest.fixture(scope="module")
def url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    with running(tmp_path_factory.mktemp("slots") / "nats") as found:
        yield found


def stored(client: Any) -> dict[str, Any]:
    """Every launch slot row with whether it ends, and the listed executions."""
    rows = {key: (json.loads(client.get(key)), client.pttl(key) > 0) for key in client.keys(f"{ROOT}:launch-slot:*")}
    return {"rows": rows, "listed": client.smembers(f"{ROOT}:launch-slots")}


def ask(slots: LaunchSlots, pick: random.Random) -> Any:
    execution, slot = f"e{pick.randint(1, 9)}", pick.choice(SLOTS)
    kind = pick.choice(("reserve", "reserve", "reserve", "ack", "named ack", "release"))
    if kind == "reserve":
        return slots.reserve_reading(slot, execution, pick.randint(0, 5), 300_000, f"e{pick.randint(1, 9)}")
    if kind == "release":
        return slots.release(execution)
    return slots.acknowledge(execution, slot if kind == "named ack" else "")


@pytest.mark.feature("launch-slots-on-records")
def test_random_launches_answer_and_store_the_same(url: str, monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.store_double import StoreDouble

    memory: Any = StoreDouble()
    now = memory.time()[0] * 1000
    hives = [{"id": "fresh", "heartbeat_at": now + 60_000}, {"id": "stale", "heartbeat_at": now - 600_000}]
    monkeypatch.setattr(registry, "hives", lambda client: hives)
    report = {"codex:a-b": 1, "codex:a_b": 1, "_executions": {"codex:a_b": ["e1", "e2"], "claude:one": ["e3"]}}
    answers: list[Any] = []
    with opened(url, "slots") as records:
        clients = (memory, records)
        for client in clients:
            for hive in hives:
                client.set(f"{ROOT}:hive:{hive['id']}:sessions", json.dumps(report))
        for number in range(150):
            if number % 11 == 0:
                for client in clients:
                    client.delete(f"{ROOT}:launch-slot:e{number % 9 + 1}")
            on_memory, on_records = (ask(LaunchSlots(client), random.Random(number)) for client in clients)
            assert on_records == on_memory, number
            assert stored(records) == stored(memory), number
            answers.append(on_memory)
    assert {found for found in answers if isinstance(found, bool)} == {True, False}
    assert {found.accepted for found in answers if not isinstance(found, bool)} == {True, False}


def meanwhile(monkeypatch: pytest.MonkeyPatch, change: Callable[[], object]) -> list[str]:
    """Make change once, after a reservation read everything and before it commits. The answer names the execution of
    every row a step then stages, once more for each time the step runs again."""
    store, staged = reservation._Launch.store, list[str]()

    def late(launch: Any, commands: Any, row: dict[str, str], life_ms: int) -> None:
        staged.append(launch.execution)
        if len(staged) == 1:
            change()
        store(launch, commands, row, life_ms)

    monkeypatch.setattr(reservation._Launch, "store", late)
    return staged


@pytest.mark.feature("launch-slots-on-records")
def test_a_heartbeat_does_not_make_a_reservation_run_again(url: str, monkeypatch: pytest.MonkeyPatch) -> None:
    held = ["e0", "e1", "e2"]
    with opened(url, "heartbeats") as records:
        hives = [{"id": "one", "heartbeat_at": records.time()[0] * 1000}]
        monkeypatch.setattr(registry, "hives", lambda client: hives)
        slots = LaunchSlots(records)
        for execution in held:
            assert slots.acknowledge(execution, "claude:one")

        def heartbeat() -> None:
            records.set(f"{ROOT}:hive:one:sessions", json.dumps({"claude:one": 3}))
            slots.refresh(held, 200_000)

        staged = meanwhile(monkeypatch, heartbeat)
        assert slots.reserve_reading("claude:one", "e9", 4, 300_000) == SlotReading(True, 3)
        assert staged == ["e9"]
        assert records.pttl(f"{ROOT}:launch-slot:e0") > 45_000


@pytest.mark.feature("launch-slots-on-records")
def test_a_row_that_ends_while_its_first_report_arrives_still_counts(url: str, monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.inbox.record_store import Commands

    with opened(url, "first-report") as records:
        monkeypatch.setattr(registry, "hives", lambda client: [{"id": "one", "heartbeat_at": records.time()[0] * 1000}])
        slots = LaunchSlots(records)
        assert slots.acknowledge("e0", "claude:one")
        glance, asked = Commands.glance, list[int]()

        def then_reported(commands: Any, keys: list[str]) -> list[str | None]:
            found = glance(commands, keys)
            asked.append(len(keys))
            if len(asked) == 1:
                report = {"claude:one": 1, "_executions": {"claude:one": ["e0"]}}
                records.set(f"{ROOT}:hive:one:sessions", json.dumps(report))
                records.delete(f"{ROOT}:launch-slot:e0")
            return found

        monkeypatch.setattr(Commands, "glance", then_reported)
        assert slots.reserve_reading("claude:one", "e9", 1, 300_000) == SlotReading(False, 1)
        assert asked == [2]


@pytest.mark.feature("launch-slots-on-records")
@pytest.mark.parametrize("expired", [True, False])
def test_a_row_that_comes_alive_during_a_reservation_is_kept(
    url: str, monkeypatch: pytest.MonkeyPatch, expired: bool
) -> None:
    monkeypatch.setattr(registry, "hives", lambda client: [])
    with opened(url, f"alive-{expired}") as records:
        slots = LaunchSlots(records)
        assert slots.reserve("claude:one", "e0", 1, 300_000)
        if expired:
            records.delete(f"{ROOT}:launch-slot:e0")
        meanwhile(monkeypatch, lambda: slots.acknowledge("e0", "claude:one"))
        assert slots.reserve_reading("claude:one", "e9", 4, 300_000, "e0") == SlotReading(True, 1)
        assert records.smembers(f"{ROOT}:launch-slots") == {"e0", "e9"}
        assert json.loads(records.get(f"{ROOT}:launch-slot:e0"))["state"] == "live"


@pytest.mark.feature("launch-slots-on-records")
@pytest.mark.parametrize("name", FILES)
def test_the_launch_slot_tests_hold_on_records(url: str, name: str, tmp_path: Path) -> None:
    hold(url, name, tmp_path / "stored")
