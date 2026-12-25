"""A warm writer export answer whose caller hangs up stops and frees its database slot, and a short write keeps a
pool slot while exports hold theirs."""

import json
import re
import socket
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from email.message import Message
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import psycopg2
import psycopg2.extensions
import pytest

from scripts.swarm_ledger import ledger_server, warm_writer
from scripts.swarm_ledger.repository import postgres
from scripts.tick.adapters import database_ledger

ADDRESS = "postgresql://ledger@db.test/ledger"
EXPORT_READ = "SELECT path, value FROM fields WHERE slug=?"
WRITE = "INSERT INTO events VALUES (?)"
WAIT_S = 10.0


@dataclass
class Database:
    """The fake Postgres server: the connections it opened, whether an export read holds until released, whether a
    held read ignores a cancel, and whether an export answer stalls between two reads until released."""

    made: list["Raw"] = field(default_factory=list)
    released: threading.Event = field(default_factory=threading.Event)
    holding: bool = True
    stubborn: bool = False
    stalling: bool = False
    stalled: threading.Event = field(default_factory=threading.Event)


class Raw:
    """A pooled connection double that records whether it was cancelled or closed."""

    def __init__(self, database: Database) -> None:
        self.database = database
        self.closed = False
        self.running = threading.Event()
        self.cancelled = threading.Event()

    def cursor(self, name: str | None = None) -> "Cursor":
        return Cursor(self)

    def get_transaction_status(self) -> int:
        return psycopg2.extensions.TRANSACTION_STATUS_IDLE

    def cancel(self) -> None:
        self.cancelled.set()

    def commit(self) -> None:
        pass

    def rollback(self) -> None:
        if self.closed:
            raise psycopg2.InterfaceError("connection already closed")

    def close(self) -> None:
        self.closed = True


class Cursor:
    """A cursor whose export read holds until its connection is cancelled or the fake server releases it."""

    def __init__(self, raw: Raw) -> None:
        self.raw = raw

    def execute(self, sql: str, parameters: Any = ()) -> None:
        database = self.raw.database
        if "FROM fields" not in sql or not database.holding:
            return
        self.raw.running.set()
        while not database.released.is_set():
            if self.raw.cancelled.is_set() and not database.stubborn:
                raise psycopg2.extensions.QueryCanceledError("canceling statement due to user request")
            time.sleep(0.01)

    def fetchone(self) -> tuple[int, int]:
        return (100, 3)

    def __enter__(self) -> "Cursor":
        return self

    def __exit__(self, *args: object) -> bool:
        return False


def exported(
    database: Database, slug: str, path: str, payload: dict[str, Any] | None, extra: Mapping[str, str]
) -> tuple[Message, int, bytes]:
    """The writer's answer to one request: an export read on a pooled connection, and on a stalling server a second
    read after a stall in between."""
    connection = postgres.Connection(ADDRESS)
    try:
        with connection:
            connection.execute(EXPORT_READ, (slug,))
            if database.stalling:
                database.stalled.set()
                database.released.wait(WAIT_S)
                connection.execute(EXPORT_READ, (slug,))
    finally:
        connection.close()
    return Message(), 200, b"{}"


@pytest.fixture
def database(monkeypatch: pytest.MonkeyPatch) -> Database:
    """A fake Postgres server behind a fresh pool."""
    found = Database()

    def connect(*args: Any, **kwargs: Any) -> Raw:
        raw = Raw(found)
        found.made.append(raw)
        return raw

    monkeypatch.setattr(psycopg2, "connect", connect)
    monkeypatch.setattr(postgres, "POOLS", {})
    return found


def until(condition: Callable[[], bool], seconds: float) -> bool:
    """Whether ``condition`` holds within ``seconds``."""
    deadline = time.monotonic() + seconds
    while not condition():
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.01)
    return True


def accepting(where: Path) -> bool:
    """Whether a writer accepts connections on ``where``."""
    try:
        warm_writer.connected(1.0, where).close()
    except OSError:
        return False
    return True


@pytest.fixture
def writer(memory_path: Path, database: Database, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """A warm writer on a tmpfs socket whose every answer runs one export read on the fake server."""
    monkeypatch.setattr(warm_writer, "revision", lambda root: "same")
    monkeypatch.setattr(ledger_server, "scheduled_wait", lambda interval, timeout=None: time.sleep(interval))
    store = SimpleNamespace(repository=SimpleNamespace(copies=None))
    monkeypatch.setattr(database_ledger, "services", lambda: store)
    monkeypatch.setattr(database_ledger, "replied", partial(exported, database))
    where = memory_path / "w.sock"
    stopped = threading.Event()
    served = threading.Thread(target=warm_writer.serve, args=(where, stopped, 0.05), daemon=True)
    served.start()
    assert until(lambda: accepting(where), WAIT_S)
    yield where
    database.released.set()
    stopped.set()
    served.join(WAIT_S)


def asked(where: Path, path: str = "export") -> socket.socket:
    """A caller that sent the writer on ``where`` one request for ``path`` and waits for its answer."""
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(WAIT_S)
    sock.connect(str(where))
    request = {"slug": "s", "path": path, "payload": {}, "principal": "", "headers": {}}
    sock.sendall(json.dumps(request).encode())
    sock.shutdown(socket.SHUT_WR)
    return sock


@pytest.mark.feature("ledger-export-answer-abandoned")
def test_an_export_its_caller_waits_for_returns_its_connection_to_the_idle_pool(
    database: Database, writer: Path
) -> None:
    database.holding = False
    with asked(writer) as sock, sock.makefile("rb") as reply:
        assert reply.read() == b"200\n{}"
    pool = postgres.pool(ADDRESS)
    assert len(database.made) == 1
    assert not database.made[0].closed
    assert pool.idle == database.made
    assert pool.opened == 1


@pytest.mark.feature("ledger-export-answer-abandoned")
def test_an_export_whose_caller_hangs_up_is_cancelled_and_its_connection_closed(
    database: Database, writer: Path
) -> None:
    sock = asked(writer)
    assert until(lambda: bool(database.made) and database.made[0].running.is_set(), WAIT_S)
    raw = database.made[0]
    pool = postgres.pool(ADDRESS)
    sock.close()
    assert raw.cancelled.wait(WAIT_S)
    assert until(lambda: raw.closed and pool.opened == 0, WAIT_S)
    assert raw not in pool.idle


@pytest.mark.wall_clock
@pytest.mark.feature("ledger-export-answer-abandoned")
def test_a_short_write_takes_a_connection_while_an_abandoned_export_runs(
    database: Database, writer: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_LEDGER_POOL_SHARE", "0.02")
    database.stubborn = True
    abandoned = asked(writer)
    assert until(lambda: bool(database.made) and database.made[0].running.is_set(), WAIT_S)
    abandoned.close()
    with asked(writer):
        assert not until(lambda: len(database.made) == 2, 0.5)
        started = time.monotonic()
        connection = postgres.Connection(ADDRESS)
        try:
            with connection:
                connection.execute(WRITE, (1,))
        finally:
            connection.close()
        assert time.monotonic() - started < 4.0


@pytest.mark.feature("ledger-export-answer-abandoned")
def test_exports_hold_at_most_half_the_pool_and_a_write_takes_the_rest(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    pool = postgres.Pool(ADDRESS)
    exports = [pool.take(export=True) for _ in range(5)]
    with monkeypatch.context() as patched:
        clock = iter((0.0, 5.0))
        patched.setattr(postgres.time, "monotonic", lambda: next(clock))
        with pytest.raises(postgres.sqlite3.OperationalError, match="^ledger database pool export share exhausted$"):
            pool.take(export=True)
    assert pool.exporting == 5
    write = pool.take()
    assert write not in exports
    pool.give(exports.pop())
    pool.dismiss()
    assert pool.take(export=True) not in exports
    assert pool.exporting == 5
    assert len(database.made) == 6


@pytest.mark.feature("ledger-export-answer-abandoned")
def test_an_export_the_full_pool_refuses_gives_back_its_export_slot(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_LEDGER_POOL_SHARE", "0.02")
    pool = postgres.Pool(ADDRESS)
    held = [pool.take(), pool.take()]
    clock = iter((0.0, 5.0))
    monkeypatch.setattr(postgres.time, "monotonic", lambda: next(clock))
    with pytest.raises(postgres.sqlite3.OperationalError, match="^ledger database pool capacity exhausted$"):
        pool.take(export=True)
    assert pool.exporting == 0
    assert pool.opened == len(held)


@pytest.mark.feature("ledger-export-answer-abandoned")
def test_a_pool_of_two_waits_out_the_checkout_deadline_for_its_one_export_slot(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_LEDGER_POOL_SHARE", "0.02")
    pool = postgres.Pool(ADDRESS)
    pool.take(export=True)
    waits: list[float | None] = []

    def wait(timeout: float | None = None) -> bool:
        waits.append(timeout)
        return True

    with monkeypatch.context() as patched:
        clock = iter((0.0, 4.5, 5.0))
        patched.setattr(postgres.time, "monotonic", lambda: next(clock))
        patched.setattr(pool.exports, "wait", wait)
        with pytest.raises(postgres.sqlite3.OperationalError, match="^ledger database pool export share exhausted$"):
            pool.take(export=True)
    assert waits == [0.5]
    assert pool.exporting == 1
    assert len(database.made) == 1


@pytest.mark.feature("ledger-export-answer-abandoned")
def test_an_export_stalled_between_reads_closes_its_connection_once_its_caller_hangs_up(
    database: Database, writer: Path
) -> None:
    database.holding = False
    database.stalling = True
    sock = asked(writer)
    assert database.stalled.wait(WAIT_S)
    raw = database.made[0]
    sock.close()
    assert until(lambda: raw.closed, WAIT_S)
    assert not database.released.is_set()


CALLS: dict[str, Callable[[postgres.Connection], object]] = {
    "execute": lambda connection: connection.execute(EXPORT_READ, ("s",)),
    "stream": lambda connection: list(connection.stream(EXPORT_READ, ("s",))),
    "executemany": lambda connection: connection.executemany(WRITE, [(1,)]),
    "lock_ledger": lambda connection: connection.lock_ledger("s"),
    "commit": lambda connection: connection.commit(),
}


@pytest.mark.feature("ledger-export-answer-abandoned")
@pytest.mark.parametrize("call", list(CALLS.values()), ids=list(CALLS))
def test_an_abandoned_export_starts_no_statement_and_closes_its_connection(
    database: Database, call: Callable[[postgres.Connection], object]
) -> None:
    export = postgres.Export()
    with postgres.exporting(export):
        connection = postgres.Connection(ADDRESS)
    export.abandon()
    with pytest.raises(postgres.sqlite3.OperationalError, match=f"^{re.escape(postgres.ABANDONED)}$"), connection:
        call(connection)
    connection.close()
    pool = postgres.pool(ADDRESS)
    assert database.made[0].cancelled.is_set()
    assert database.made[0].closed
    assert (pool.opened, pool.exporting, pool.idle) == (0, 0, [])


@pytest.mark.feature("ledger-export-answer-abandoned")
def test_an_abandoned_export_takes_no_new_connection(database: Database) -> None:
    export = postgres.Export()
    export.abandon()
    with (
        postgres.exporting(export),
        pytest.raises(postgres.sqlite3.OperationalError, match=f"^{re.escape(postgres.ABANDONED)}$"),
    ):
        postgres.Connection(ADDRESS)
    assert database.made == []


@pytest.mark.feature("ledger-export-answer-abandoned")
def test_exports_wait_for_the_pool_to_measure_the_server_before_a_second_takes_a_slot(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    opening, measured = threading.Event(), threading.Event()
    connect = psycopg2.connect

    def slow(*args: Any, **kwargs: Any) -> Raw:
        opening.set()
        assert measured.wait(WAIT_S)
        return connect(*args, **kwargs)

    monkeypatch.setattr(psycopg2, "connect", slow)
    pool = postgres.Pool(ADDRESS)
    with ThreadPoolExecutor(max_workers=2) as threads:
        first = threads.submit(pool.take, export=True)
        assert opening.wait(WAIT_S)
        second = threads.submit(pool.take, export=True)
        assert not until(lambda: pool.exporting == 2, 0.3)
        measured.set()
        taken = [first.result(WAIT_S), second.result(WAIT_S)]
    assert pool.exporting == 2
    assert taken == database.made
