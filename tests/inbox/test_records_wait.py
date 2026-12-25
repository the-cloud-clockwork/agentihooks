"""How often and how long a read of several records waits for a server that is behind the stream's leader."""

import asyncio
import json
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.inbox import records
from scripts.inbox.records import Record, Records

pytestmark = pytest.mark.unit

NEWEST = 7
BEHIND = NEWEST - 1
Answers = list[tuple[float, int]]


class Clock:
    """Moved only by the pauses of a read and by the time each answer names."""

    def __init__(self) -> None:
        self.now = 0.0
        self.pauses: list[float] = []

    def monotonic(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.pauses.append(seconds)
        self.now += seconds


class Connection:
    """A stream whose leader holds NEWEST. Each batch request is answered at the next of the given times by a server
    that holds the sequence given with it, and only one that holds NEWEST sends the records. Every answer names left
    as the count it had no room for."""

    max_payload = 4096
    subject = "_INBOX.proof"
    _prefix = "$JS.API"

    def __init__(self, clock: Clock, answers: Answers, left: int = 0) -> None:
        self._nc = self
        self.clock, self.answers, self.left, self.asked = clock, answers, left, 0
        self.messages: Iterator[SimpleNamespace] = iter(())

    def new_inbox(self) -> str:
        return self.subject

    async def subscribe(self, subject: str) -> "Connection":
        return self

    async def unsubscribe(self) -> None:
        self.messages = iter(())

    async def publish(self, subject: str, data: bytes, reply: str) -> None:
        self.clock.now, upto = self.answers[self.asked]
        self.asked += 1
        names = json.loads(data)["multi_last"][:-1]
        rows = [
            {"Nats-Last-Sequence": str(before), "Nats-Sequence": str(before + 1), "Nats-Subject": name}
            for before, name in enumerate(names if upto == NEWEST else [])
        ]
        end = {"Status": "204", "Nats-Last-Sequence": str(len(rows)), "Nats-UpTo-Sequence": str(upto)}
        found = [*rows, {**end, "Nats-Num-Pending": str(self.left)}]
        self.messages = iter([SimpleNamespace(data=b"batch", headers=headers) for headers in found])

    async def next_msg(self, timeout: float) -> SimpleNamespace:
        return next(self.messages)

    async def request(self, subject: str, data: bytes, timeout: float) -> SimpleNamespace:
        info = {"cluster": {"leader": "n1"}, "state": {"last_seq": NEWEST}}
        return SimpleNamespace(data=json.dumps(info).encode())

    async def get_msg(self, stream: str, subject: str) -> SimpleNamespace:
        return SimpleNamespace(data=b"leader", headers=None, seq=NEWEST)


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    found = Clock()
    monkeypatch.setattr(records, "time", found)
    monkeypatch.setattr(asyncio, "sleep", found.sleep)
    return found


def read(connection: Connection, keys: list[str]) -> tuple[dict[str, Record], bool]:
    config = SimpleNamespace(credentials=None)
    bus: Any = SimpleNamespace(_config=config, _nc=connection, _js=connection)
    return Records(bus, "proof", asyncio.run).at_once(keys)


@pytest.mark.feature("swarm-record-store")
def test_a_server_that_holds_nothing_yet_is_asked_again(clock: Clock) -> None:
    connection = Connection(clock, [(0.0, 0), (0.0, NEWEST)])
    assert read(connection, ["a", "b"]) == ({"a": Record(b"batch", 1), "b": Record(b"batch", 2)}, True)
    assert connection.asked == 2


@pytest.mark.feature("swarm-record-store")
def test_a_server_behind_that_had_no_room_for_every_record_is_not_asked_again(clock: Clock) -> None:
    connection = Connection(clock, [(0.0, BEHIND)], left=1)
    leader = Record(b"leader", NEWEST)
    assert read(connection, ["a", "b"]) == ({"a": leader, "b": leader}, False)
    assert (clock.pauses, connection.asked) == ([], 1)


@pytest.mark.feature("swarm-record-store")
@pytest.mark.parametrize(
    ("count", "times", "pauses"),
    [
        (2, [0.0, 0.3, 0.4, 0.5, 0.6, 0.8], [0.01, 0.02]),
        (15, [0.0, 0.4, 0.5, 0.6, 0.7, 0.9], [0.01]),
        (16, [0.0, 0.4, 0.5, 0.6, 0.7, 0.9], [0.01, 0.02, 0.04, 0.08, 0.16]),
    ],
    ids=["asked again at the very end of the wait", "sixteen names with the gate", "more names have no time limit"],
)
def test_a_server_that_stays_behind_is_asked_again_after_growing_pauses_and_then_the_leader(
    clock: Clock, count: int, times: list[float], pauses: list[float]
) -> None:
    connection = Connection(clock, [(at, BEHIND) for at in times])
    keys = [f"r{number}" for number in range(count)]
    assert read(connection, keys) == (dict.fromkeys(keys, Record(b"leader", NEWEST)), False)
    assert (clock.pauses, connection.asked) == (pauses, len(pauses) + 1)
