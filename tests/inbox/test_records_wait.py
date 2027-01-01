"""How often and how long a read of several records waits for a server that is behind the stream's leader, and how many
records one request names."""

import asyncio
import json
from collections.abc import Iterator
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest

from scripts.events.nats import Refusals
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
    as the count it had no room for. named holds the subjects of each batch request, and the leader lists held as the
    subjects below any name."""

    max_payload = 4096
    subject = "_INBOX.proof"
    _prefix = "$JS.API"

    def __init__(self, clock: Clock, answers: Answers, left: int = 0) -> None:
        self._nc = self
        self.clock, self.answers, self.left, self.asked = clock, answers, left, 0
        self.messages: Iterator[SimpleNamespace] = iter(())
        self.named: list[list[str]] = []
        self.held: list[str] = []

    def new_inbox(self) -> str:
        return self.subject

    async def subscribe(self, subject: str) -> "Connection":
        return self

    async def unsubscribe(self) -> None:
        self.messages = iter(())

    async def publish(self, subject: str, data: bytes, reply: str) -> None:
        self.clock.now, upto = self.answers[self.asked]
        self.asked += 1
        self.named.append(json.loads(data)["multi_last"])
        names = self.named[-1][:-1]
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
        state = {"last_seq": NEWEST, "subjects": dict.fromkeys(self.held, 1)}
        info = {"cluster": {"leader": "n1"}, "state": state, "total": len(self.held)}
        return SimpleNamespace(data=json.dumps(info).encode())

    async def get_msg(self, stream: str, subject: str) -> SimpleNamespace:
        return SimpleNamespace(data=b"leader", headers=None, seq=NEWEST)


def frozen(monkeypatch: pytest.MonkeyPatch) -> Clock:
    """Give the record reads a clock of their own. Only their module sees its sleep: a bus client an earlier test left
    reconnecting in this process would else turn without a pause and move the clock."""
    found = Clock()
    scoped = ModuleType("asyncio")
    vars(scoped).update({**vars(asyncio), "sleep": found.sleep})
    monkeypatch.setattr(records, "time", found)
    monkeypatch.setattr(records, "asyncio", scoped)
    return found


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    return frozen(monkeypatch)


def client(connection: Connection) -> Records:
    config = SimpleNamespace(credentials=None)
    bus: Any = SimpleNamespace(_config=config, _nc=connection, _js=connection, _refusals=Refusals())
    return Records(bus, "proof", asyncio.run)


def read(connection: Connection, keys: list[str]) -> tuple[dict[str, Record], bool]:
    return client(connection).at_once(keys)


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


@pytest.mark.feature("record-read-names-few-records")
def test_a_plain_read_names_at_most_eight_records_beside_the_gate_in_one_request(clock: Clock) -> None:
    keys = [f"r{number}" for number in range(30)]
    connection = Connection(clock, [(0.0, NEWEST)] * len(keys))
    found = client(connection).many(keys)
    assert found == {key: Record(b"batch", number % 8 + 1) for number, key in enumerate(keys)}
    assert [len(names) for names in connection.named] == [9, 9, 9, 7]
    assert [name for names in connection.named for name in names[:-1]] == [f"$KV.proof.{key}" for key in keys]
    assert {names[-1] for names in connection.named} == {f"$KV.proof.{records.GATE}"}


@pytest.mark.feature("record-read-names-few-records")
def test_a_read_of_one_moment_names_all_its_records_in_one_request(clock: Clock) -> None:
    keys = [f"r{number}" for number in range(30)]
    connection = Connection(clock, [(0.0, NEWEST)])
    found, one = read(connection, keys)
    assert one and found == {key: Record(b"batch", number + 1) for number, key in enumerate(keys)}
    assert [len(names) for names in connection.named] == [31]


@pytest.mark.feature("record-read-names-few-records")
def test_a_read_below_a_name_sends_no_wildcard_and_names_at_most_eight_records_beside_the_gate(clock: Clock) -> None:
    keys = [f"list.r{number}" for number in range(10)]
    connection = Connection(clock, [(0.0, NEWEST)] * len(keys))
    connection.held = [f"$KV.proof.{key}" for key in keys]
    found = client(connection).below("list")
    assert found == {key: Record(b"batch", number % 8 + 1) for number, key in enumerate(keys)}
    assert [len(names) for names in connection.named] == [9, 3]
    assert not [name for names in connection.named for name in names if {"*", ">"} & set(name.split("."))]


@pytest.mark.feature("record-read-names-few-records")
def test_a_read_below_a_name_leaves_out_the_record_beside_it_and_takes_no_page_of_a_server_behind(clock: Clock) -> None:
    connection = Connection(clock, [(0.0, BEHIND), (0.0, NEWEST)])
    connection.held = ["$KV.proof.list.r0", "$KV.proof.list.head"]
    assert client(connection).below("list", "list.head", NEWEST) == {"list.r0": Record(b"batch", 1)}
    assert (clock.pauses, connection.asked) == ([0.01], 2)


@pytest.fixture
def loop() -> Iterator[asyncio.AbstractEventLoop]:
    found = asyncio.new_event_loop()
    yield found
    found.close()


def paged(connection: Connection, loop: asyncio.AbstractEventLoop, read: list[int]) -> Records:
    """A client whose runner notes how many names beside the gate each of its calls asked for."""

    def run(call: Any) -> Any:
        before = len(connection.named)
        try:
            return loop.run_until_complete(call)
        finally:
            read.append(sum(len(names) - 1 for names in connection.named[before:]))

    config = SimpleNamespace(credentials=None)
    bus: Any = SimpleNamespace(_config=config, _nc=connection, _js=connection)
    return Records(bus, "proof", run)


@pytest.mark.feature("record-listing-pages")
def test_a_read_below_a_name_reads_its_records_a_page_a_call(clock: Clock, loop: asyncio.AbstractEventLoop) -> None:
    keys = [f"list.r{number}" for number in range(2 * records.LISTED + 3)]
    connection = Connection(clock, [(0.0, NEWEST)] * len(keys))
    connection.held = [f"$KV.proof.{key}" for key in keys]
    read: list[int] = []
    found = paged(connection, loop, read).below("list")
    assert sorted(found) == sorted(keys)
    assert [count for count in read if count] == [records.LISTED, records.LISTED, 3]


@pytest.mark.feature("record-listing-pages")
def test_the_headers_below_a_name_are_read_a_page_a_call(clock: Clock, loop: asyncio.AbstractEventLoop) -> None:
    keys = [f"list.r{number}" for number in range(records.LISTED + 3)]
    connection = Connection(clock, [(0.0, NEWEST)] * len(keys))
    connection.held = [f"$KV.proof.{key}" for key in keys]
    read: list[int] = []
    found = paged(connection, loop, read).notes("list")
    assert sorted(found) == sorted(keys)
    assert [count for count in read if count] == [records.LISTED, 3]


@pytest.mark.feature("record-listing-replies")
@pytest.mark.parametrize(
    ("fault", "error", "replies", "sequence"),
    [
        ("first", records.BusTimeout, 0, 0),
        ("terminal", records.BusTimeout, 2, 2),
        ("cancelled", asyncio.CancelledError, 2, 2),
        ("sequence", records.BusTimeout, 2, 1),
    ],
)
def test_a_failed_answer_names_its_reply_progress_without_values(
    clock: Clock,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    fault: str,
    error: type[BaseException],
    replies: int,
    sequence: int,
) -> None:
    connection = Connection(clock, [(0.0, NEWEST)])
    next_msg, calls = connection.next_msg, 0

    async def next_reply(timeout: float) -> SimpleNamespace:
        nonlocal calls
        assert timeout == 5.0
        calls += 1
        clock.now += 0.125
        if fault == "first" or calls == 3:
            raise error("private-exception")
        message = await next_msg(timeout)
        if fault == "sequence" and calls == 2:
            message.headers["Nats-Last-Sequence"] = "999"
        return message

    monkeypatch.setattr(connection, "next_msg", next_reply)
    with pytest.raises(error):
        read(connection, ["private-a", "private-b"])
    reports = [row for row in caplog.messages if row.startswith("record-listing-answer ")]
    assert len(reports) == 1
    report = json.loads(reports[0].removeprefix("record-listing-answer "))
    assert report["stream"] == "KV_proof"
    assert report["reply"] == "_INBOX.proof"
    assert report["subjects"] == 3
    assert report["replies"] == replies
    assert report["last_sequence"] == sequence
    assert report["last_status"] is None
    assert report["phase"] == ("check" if fault == "sequence" else "reply")
    assert report["outcome"] == error.__name__
    assert report["wall_ms"] == calls * 125
    assert report["requested_at"] <= report["published_at"] <= report["finished_at"]
    if replies:
        assert report["published_at"] <= report["last_reply_at"] <= report["finished_at"]
    else:
        assert report["last_reply_at"] is None
    assert "private" not in reports[0]
    assert "batch" not in reports[0]
    assert list(connection.messages) == []


@pytest.mark.feature("record-listing-replies")
@pytest.mark.parametrize("seconds", [0.0, 2.0])
def test_only_a_slow_completed_answer_logs_its_terminal_reply(
    clock: Clock, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, seconds: float
) -> None:
    connection = Connection(clock, [(0.0, NEWEST)])
    next_msg = connection.next_msg

    async def next_reply(timeout: float) -> SimpleNamespace:
        clock.now += seconds / 3
        return await next_msg(timeout)

    monkeypatch.setattr(connection, "next_msg", next_reply)
    assert read(connection, ["a", "b"]) == ({"a": Record(b"batch", 1), "b": Record(b"batch", 2)}, True)
    reports = [row for row in caplog.messages if row.startswith("record-listing-answer ")]
    assert len(reports) == (1 if seconds else 0)
    if seconds:
        report = json.loads(reports[0].removeprefix("record-listing-answer "))
        assert report["replies"] == 3
        assert report["last_sequence"] == 2
        assert report["last_status"] == "204"
        assert report["phase"] == "complete"
        assert report["outcome"] == "returned"
        assert report["wall_ms"] == pytest.approx(2000)
    assert list(connection.messages) == []


@pytest.mark.feature("record-listing-replies")
def test_a_failed_diagnostic_does_not_replace_the_read_failure_or_skip_cleanup(
    clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    connection = Connection(clock, [(0.0, NEWEST)])
    lost = records.BusTimeout("private-error")

    async def next_reply(timeout: float) -> SimpleNamespace:
        raise lost

    def broken(*args: object, **kwargs: object) -> None:
        raise OSError("logging failed")

    monkeypatch.setattr(connection, "next_msg", next_reply)
    monkeypatch.setattr("logging.Logger.warning", broken)
    with pytest.raises(records.BusTimeout) as raised:
        read(connection, ["a", "b"])
    assert raised.value is lost
    assert list(connection.messages) == []


@pytest.mark.feature("record-listing-replies")
def test_a_fast_server_status_is_logged_without_changing_the_fallback(
    clock: Clock, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    connection = Connection(clock, [(0.0, NEWEST)])

    async def refused(timeout: float) -> SimpleNamespace:
        return SimpleNamespace(data=b"private-error", headers={"Status": "503"})

    monkeypatch.setattr(connection, "next_msg", refused)
    assert read(connection, ["private-a", "private-b"]) == (
        {"private-a": Record(b"leader", NEWEST), "private-b": Record(b"leader", NEWEST)},
        False,
    )
    reports = [row for row in caplog.messages if row.startswith("record-listing-answer ")]
    assert len(reports) == 1
    report = json.loads(reports[0].removeprefix("record-listing-answer "))
    assert report["last_status"] == "503"
    assert report["phase"] == report["outcome"] == "status"
    assert report["replies"] == 1
    assert report["last_sequence"] == 0
    assert report["wall_ms"] == 0
    assert "private" not in reports[0]
    assert list(connection.messages) == []
