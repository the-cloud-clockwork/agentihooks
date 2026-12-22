"""A launch slot is reserved, acknowledged and released the same on Redis, by the script, and on NATS records, by the
step."""

import json
import random
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from scripts.hive import registry
from scripts.routing.reservation import LaunchSlots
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
    import fakeredis

    redis: Any = fakeredis.FakeRedis(decode_responses=True)
    now = redis.time()[0] * 1000
    hives = [{"id": "fresh", "heartbeat_at": now + 60_000}, {"id": "stale", "heartbeat_at": now - 600_000}]
    monkeypatch.setattr(registry, "hives", lambda client: hives)
    report = {"codex:a-b": 1, "codex:a_b": 1, "_executions": {"codex:a_b": ["e1", "e2"], "claude:one": ["e3"]}}
    answers: list[Any] = []
    with opened(url, "slots") as records:
        clients = (redis, records)
        for client in clients:
            for hive in hives:
                client.set(f"{ROOT}:hive:{hive['id']}:sessions", json.dumps(report))
        for number in range(150):
            if number % 11 == 0:
                for client in clients:
                    client.delete(f"{ROOT}:launch-slot:e{number % 9 + 1}")
            on_redis, on_records = (ask(LaunchSlots(client), random.Random(number)) for client in clients)
            assert on_records == on_redis, number
            assert stored(records) == stored(redis), number
            answers.append(on_redis)
    assert {found for found in answers if isinstance(found, bool)} == {True, False}
    assert {found.accepted for found in answers if not isinstance(found, bool)} == {True, False}


@pytest.mark.feature("launch-slots-on-records")
@pytest.mark.parametrize("name", FILES)
def test_the_launch_slot_tests_hold_on_records(url: str, name: str, tmp_path: Path) -> None:
    hold(url, name, tmp_path / "stored")
