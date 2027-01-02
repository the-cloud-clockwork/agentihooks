import itertools
import os
import re
import socket
import sqlite3
import sys
import threading
import time
from collections.abc import Callable, Generator, Iterable, Iterator, Mapping
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from functools import partial
from pathlib import Path
from types import ModuleType, TracebackType
from typing import Any

from scripts.swarm_ledger import lock_timing, request_metrics

from . import hierarchy, host_entries, refresh
from .entry import Entry
from .sqlite import BEGIN, BEGIN_IMMEDIATE, ROWS_SCHEMA, SCHEMA, TABLES_SQL, TOKEN, Snapshot, SQLiteLedgerRepository

URL = "AGENTIHOOKS_SWARM_DATABASE_URL"
SCRATCH_SHARED = "AGENTIHOOKS_SCRATCH_SHARED_DATABASE"
WRITER_LOCK = 0x4C454447
LEDGER_LOCK = 0x4C454453
LEDGER_WRITE = f"SELECT pg_advisory_xact_lock_shared({WRITER_LOCK})"
LEDGER_ONLY = f"SELECT pg_advisory_xact_lock({LEDGER_LOCK}, hashtext(?))"
KEPT = 8
EXPORT_SHARE = 0.5
ABANDONED = "the export's caller hung up"
LIVENESS = "SELECT 1 AS alive"
DATABASE_TIME = "SELECT (extract(epoch FROM clock_timestamp()) * 1000)::bigint"
STREAM_ROWS = 2000
STREAMS = itertools.count()
LOCK_WAIT = 10
LOCK_TRIES = 3
LOCK_REFUSED = f"the ledger writer lock was not granted in {LOCK_TRIES} waits of {LOCK_WAIT} seconds"
# version 1 records the changed rows that replicas refresh from; a writer without them makes every replica rebuild
VERSION = 1
REQUIRED = 1
VERSION_SETTING = "agentihooks.ledger_writer_version"
REFUSED_CODE = "LW001"
SESSION = {
    "options": f"-c lock_timeout={LOCK_WAIT}s -c idle_in_transaction_session_timeout=15s -c statement_timeout=60s"
    f" -c {VERSION_SETTING}={VERSION}",
    "connect_timeout": 10,
    # keepalives probe only an idle socket; this ends a request whose bytes a dead link never acknowledges
    "tcp_user_timeout": 30000,
    "keepalives": 1,
    "keepalives_idle": 30,
    "keepalives_interval": 10,
    "keepalives_count": 3,
}
READ_SNAPSHOT = "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ"
# the first start after an upgrade builds row indexes over every stored ledger
SCHEMA_STATEMENTS_UNTIMED = "SET LOCAL statement_timeout = 0"
SCHEMA_STATEMENTS_SERIAL = "SET LOCAL max_parallel_maintenance_workers = 0"
TABLES = "SELECT table_name FROM information_schema.tables WHERE table_schema=current_schema()"
STATEMENTS = {
    BEGIN_IMMEDIATE: f"SELECT pg_advisory_xact_lock({WRITER_LOCK})",
    TABLES_SQL: TABLES,
    "SELECT 1 FROM sqlite_master WHERE name='hosted_fences'": f"{TABLES} AND table_name='hosted_fences'",
    "SELECT 1 FROM sqlite_master WHERE name='fields_crew'": "SELECT 1 WHERE to_regclass('fields_crew') IS NOT NULL",
}
REWRITES = (
    (
        hierarchy.ORDER,
        "((CASE n.kind WHEN 'plan' THEN 0 WHEN 'phase' THEN 1 WHEN 'slice' THEN 2 ELSE 3 END)::text"
        " || '.' || lpad(n.position::text, 9, '0'))",
    ),
    ("n.parent_id IS :node", "n.parent_id IS NOT DISTINCT FROM :node"),
    (":node IS NOT NULL FROM", "CASE WHEN :node IS NULL THEN 0 ELSE 1 END FROM"),
    ("CROSS JOIN work_nodes n ON", "JOIN work_nodes n ON"),
    ("GROUP BY n.node_id ", "GROUP BY n.node_id, n.kind, n.parent_id, n.position "),
)
IGNORE = "INSERT OR IGNORE INTO "
UNFENCEABLE = "PRAGMA table_info"
NAMED = re.compile(r"(?<![:\w]):(\w+)")
REFUSAL_REASON = ", the oldest the shared database allows; update its code and restart it"
REFUSED_LOCK = 0x4C574652
REFUSED_SHIFT = 65536
FLOOR_SCHEMA = "CREATE TABLE IF NOT EXISTS writer_floor (name TEXT PRIMARY KEY, version INTEGER NOT NULL);\n"
OUTBOX_SCHEMA = "ALTER TABLE outbox_sent ADD COLUMN IF NOT EXISTS sent_at INTEGER NOT NULL DEFAULT 0;\n"
RAISE_FLOOR = (
    "INSERT INTO writer_floor VALUES ('ledger', ?) ON CONFLICT (name)"
    " DO UPDATE SET version = GREATEST(writer_floor.version, EXCLUDED.version)"
)
FLOOR = "SELECT version FROM writer_floor WHERE name = 'ledger'"
# a session advisory lock outlives the refused transaction, so allowed writers can see who was refused
MARK_REFUSED = "SELECT pg_try_advisory_lock(?, ?)"
REFUSED_WRITERS = (
    "SELECT DISTINCT COALESCE(host(a.client_addr), 'an unseen client'),"
    f" l.objid::BIGINT / {REFUSED_SHIFT}, l.objid::BIGINT % {REFUSED_SHIFT} FROM pg_locks l"
    " JOIN pg_stat_activity a ON a.pid = l.pid WHERE l.locktype = 'advisory' AND l.classid = ? AND l.objsubid = 2"
    " AND l.database = (SELECT oid FROM pg_database WHERE datname = current_database())"
    " ORDER BY 1, 2, 3"
)
GUARD = f"""CREATE OR REPLACE FUNCTION ledger_writer_floor() RETURNS trigger LANGUAGE plpgsql AS $guard$
DECLARE
  writer BIGINT := COALESCE(NULLIF(current_setting('{VERSION_SETTING}', true), ''), '0')::BIGINT;
  required BIGINT := (SELECT version FROM writer_floor WHERE name = 'ledger');
BEGIN
  IF writer < required
    AND NOT EXISTS (SELECT 1 FROM row_changes WHERE slug = NEW.slug AND generation = NEW.generation) THEN
    PERFORM pg_try_advisory_lock({REFUSED_LOCK}, (writer * {REFUSED_SHIFT} + required)::INTEGER);
    RAISE EXCEPTION USING ERRCODE = '{REFUSED_CODE}', MESSAGE = 'ledger writer version ' || writer
      || ' is below version ' || required || '{REFUSAL_REASON}';
  END IF;
  RETURN NEW;
END
$guard$"""
GUARD_TRIGGER = (
    "CREATE OR REPLACE TRIGGER ledger_writer_floor BEFORE UPDATE ON ledgers FOR EACH ROW"
    " WHEN (NEW.generation IS DISTINCT FROM OLD.generation) EXECUTE FUNCTION ledger_writer_floor()"
)


class Refused(sqlite3.DatabaseError):
    pass


def refusal(version: int, required: int) -> str:
    return f"ledger writer version {version} is below version {required}{REFUSAL_REASON}"


ROLE: str | None = None


def serve_as(role: str) -> None:
    """Name every ledger connection this process opens from now on by ``role``."""
    global ROLE
    ROLE = role


def application_name() -> str:
    """``role@host``: the role a service registered, else the program this process runs, and this host."""
    return f"{ROLE or Path(sys.argv[0]).name}@{socket.gethostname()}"


def url(env: Mapping[str, str]) -> str | None:
    address = env.get(URL) or None
    if address and scratch(env) and env.get(SCRATCH_SHARED) != "1":
        return None
    return address


def scratch(env: Mapping[str, str]) -> bool:
    folder = env.get("LEDGER_DIR")
    return bool(folder) and Path(folder).expanduser().resolve().is_relative_to((Path.home() / "scratchpad").resolve())


def translate(sql: str, named: bool = False) -> str:
    """The Postgres text of a statement the ledger repository writes for SQLite, with psycopg placeholders."""
    statement = STATEMENTS.get(sql, sql)
    for old, new in REWRITES:
        statement = statement.replace(old, new)
    if statement.startswith(IGNORE):
        statement = f"INSERT INTO {statement.removeprefix(IGNORE)} ON CONFLICT DO NOTHING"
    statement = statement.replace("%", "%%")
    return NAMED.sub(r"%(\1)s", statement) if named else statement.replace("?", "%s")


def ddl(script: str) -> list:
    """The SQLite schema as Postgres statements: 64 bit integers and byte ordered text, as SQLite compares them."""
    script = re.sub(r"\bINTEGER\b", "BIGINT", script)
    script = re.sub(r"\bTEXT\b", 'TEXT COLLATE "C"', script)
    return [statement.strip() for statement in script.split(";") if statement.strip()]


class Empty:
    def fetchone(self):
        return None

    def fetchall(self):
        return []

    def __iter__(self):
        return iter(())


def errors() -> ModuleType:
    import psycopg2
    import psycopg2.errors
    import psycopg2.extras

    return psycopg2


@contextmanager
def mapped() -> Iterator[None]:
    """Raise Postgres failures as the sqlite3 errors every ledger caller already handles."""
    psycopg2 = errors()
    try:
        with request_metrics.postgres():
            yield
    except psycopg2.IntegrityError as exc:
        raise sqlite3.IntegrityError(str(exc)) from exc
    except psycopg2.errors.UndefinedTable as exc:
        raise sqlite3.OperationalError(str(exc)) from exc
    except psycopg2.Error as exc:
        if exc.pgcode == REFUSED_CODE:
            raise Refused(exc.diag.message_primary) from exc
        raise sqlite3.DatabaseError(str(exc)) from exc


class Export:
    """One export answer's hold on the database: once its caller hangs up, the statements running on its connections
    are cancelled, no later statement starts and each connection closes instead of returning to the pool."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.abandoned = threading.Event()
        self.held: list[Any] = []

    def abandon(self) -> None:
        """Mark the caller gone, then cancel the statement running on each of this export's connections and close
        it, ending its transaction on the server at once."""
        with self.lock:
            self.abandoned.set()
            for raw in self.held:
                if not raw.closed:
                    raw.cancel()
                    raw.close()

    def check(self) -> None:
        """Refuse to go on once the caller hung up."""
        if self.abandoned.is_set():
            raise sqlite3.OperationalError(ABANDONED)

    def hold(self, raw: Any) -> None:
        """Count ``raw`` as this export's until it is dropped."""
        with self.lock:
            self.held.append(raw)

    def drop(self, raw: Any) -> bool:
        """Stop counting ``raw`` as this export's; whether the caller hung up, so ``raw`` must close."""
        with self.lock:
            self.held.remove(raw)
            return self.abandoned.is_set()


EXPORT: ContextVar[Export | None] = ContextVar("ledger_export", default=None)


@contextmanager
def exporting(export: Export) -> Generator[Export]:
    """Take every connection inside for ``export``."""
    token = EXPORT.set(export)
    try:
        yield export
    finally:
        EXPORT.reset(token)


class Pool:
    """Live connections to one database, bounded by this process's share of server capacity."""

    def __init__(self, address: str) -> None:
        self.address = address
        self.idle: list[Any] = []
        self.lock = threading.Condition()
        self.opened = 0
        self.cap: int | None = None
        self.exports = threading.Condition()
        self.exporting = 0

    def _open(self) -> Any:
        with mapped():
            raw = errors().connect(self.address, fallback_application_name=application_name(), **SESSION)
            try:
                if self.cap is None:
                    share = float(os.environ.get("AGENTIHOOKS_LEDGER_POOL_SHARE", "0.1"))
                    if not 0 < share < 1:
                        raise sqlite3.OperationalError("ledger pool share must be between zero and one")
                    with raw.cursor() as cursor:
                        cursor.execute(
                            "SELECT current_setting('max_connections')::int, "
                            "current_setting('superuser_reserved_connections')::int",
                            (),
                        )
                        maximum, reserved = cursor.fetchone()
                    raw.rollback()
                    self.cap = max(1, min(int(maximum * share), maximum - reserved - 1))
            except BaseException:
                raw.close()
                raise
        return raw

    def _alive(self, raw: Any) -> bool:
        if raw.closed:
            return False
        try:
            with raw.cursor() as cursor:
                cursor.execute(LIVENESS, ())
            raw.rollback()
        except errors().Error:
            return False
        return True

    def _release(self) -> None:
        with self.lock:
            self.opened -= 1
            self.lock.notify()

    def _reserve(self, deadline: float) -> Any:
        """An idle connection, or None once a slot is reserved for a new one."""
        with self.lock:
            while not self.idle and self.opened >= (self.cap or 1):
                left = deadline - time.monotonic()
                if left <= 0:
                    raise sqlite3.OperationalError("ledger database pool capacity exhausted")
                self.lock.wait(timeout=left)
            if self.idle:
                return self.idle.pop()
            self.opened += 1
            return None

    def _new(self) -> Any:
        measuring = self.cap is None
        try:
            raw = self._open()
        except BaseException:
            self._release()
            raise
        if measuring:
            with self.lock:
                self.lock.notify_all()
            with self.exports:
                self.exports.notify_all()
        return raw

    def admit(self, deadline: float) -> None:
        """Wait by ``deadline`` for one of the export slots: EXPORT_SHARE of the pool and at least one, so writes keep
        the rest of any pool of two or more while a pool of one gives its only slot to an export; one slot until the
        pool has measured the server."""
        with self.exports:
            while self.exporting >= (1 if self.cap is None else max(1, int(self.cap * EXPORT_SHARE))):
                left = deadline - time.monotonic()
                if left <= 0:
                    raise sqlite3.OperationalError("ledger database pool export share exhausted")
                self.exports.wait(timeout=left)
            self.exporting += 1

    def dismiss(self) -> None:
        """Give back one export slot."""
        with self.exports:
            self.exporting -= 1
            self.exports.notify()

    def take(self, export: bool = False) -> Any:
        """A live connection: an idle one that answers, else a new one in a slot reserved under the lock; an export
        first waits for one of the export slots."""
        deadline = time.monotonic() + 5
        if export:
            self.admit(deadline)
        try:
            raw = self._reserve(deadline)
            while raw is not None and not self._alive(raw):
                raw.close()
                self._release()
                raw = self._reserve(deadline)
            return raw if raw is not None else self._new()
        except BaseException:
            if export:
                self.dismiss()
            raise

    def discard(self, raw: Any, hold: lock_timing.Hold | None = None) -> None:
        with request_metrics.step("close"):
            raw.close()
        lock_timing.finish(hold, "close")
        self._release()

    def give(self, raw: Any, hold: lock_timing.Hold | None = None) -> None:
        with request_metrics.step("close"):
            try:
                raw.rollback()
            except errors().Error:
                raw.close()
        lock_timing.finish(hold, "close")
        with self.lock:
            if not raw.closed and len(self.idle) < KEPT:
                self.idle.append(raw)
            else:
                raw.close()
                self.opened -= 1
            self.lock.notify()


POOLS = {}
POOLS_LOCK = threading.Lock()


def pool(address: str) -> Pool:
    with POOLS_LOCK:
        return POOLS.setdefault(address, Pool(address))


BACKEND_LOOK = (
    "SELECT a.state, a.wait_event_type, a.wait_event,"
    " (extract(epoch FROM clock_timestamp() - a.state_change) * 1000)::bigint,"
    " (SELECT string_agg(b.application_name, ', ') FROM pg_stat_activity b WHERE b.pid = ANY(pg_blocking_pids(a.pid))),"
    " (SELECT count(*) FROM pg_stat_activity c WHERE c.state = 'active')"
    " FROM pg_stat_activity a WHERE a.pid = %s"
)
LOOKED = ("state", "wait_type", "wait_event", "state_ms", "blockers", "active")


def backend_look(address: str, backend: int) -> dict[str, Any]:
    """What one database backend waits on, read over a short connection of its own beside the pool."""
    since = time.monotonic()
    raw: Any = errors().connect(
        address,
        fallback_application_name=application_name(),
        connect_timeout=2,
        options="-c statement_timeout=2s",
    )
    try:
        raw.set_session(readonly=True, autocommit=True)
        opened = time.monotonic()
        with raw.cursor() as cursor:
            cursor.execute(BACKEND_LOOK, (backend,))
            row = cursor.fetchone() or ()
        return {
            **dict(zip(LOOKED, row)),
            "opened_ms": round((opened - since) * 1000),
            "asked_ms": round((time.monotonic() - opened) * 1000),
        }
    finally:
        raw.close()


HOLDERS = f"""WITH locks AS MATERIALIZED (
  SELECT pid, granted, classid::bigint AS kind, objid::bigint AS key, objsubid FROM pg_locks
  WHERE locktype = 'advisory' AND database = (SELECT oid FROM pg_database WHERE datname = current_database())
)
SELECT DISTINCT h.pid, a.xact_start::text, a.application_name,
  (SELECT max(m.key) FROM locks m WHERE m.pid = h.pid AND m.kind = {lock_timing.PROCESS_MARK} AND m.objsubid = 2),
  (SELECT array_agg(m.key) FROM locks m WHERE m.pid = h.pid AND m.kind = {lock_timing.NAME_MARK} AND m.objsubid = 2)
FROM locks w JOIN locks h ON h.granted AND h.pid <> w.pid AND (h.kind, h.key, h.objsubid) = (w.kind, w.key, w.objsubid)
  JOIN pg_stat_activity a ON a.pid = h.pid
WHERE w.pid = %s AND NOT w.granted"""


def holders_look(address: str, backend: int) -> Generator[lock_timing.Rows]:
    """Who holds the advisory lock one backend waits for, asked again for each answer taken, over a short connection of
    its own beside the pool."""
    raw: Any = errors().connect(
        address,
        fallback_application_name=application_name(),
        connect_timeout=2,
        options="-c statement_timeout=2s",
    )
    try:
        raw.set_session(readonly=True, autocommit=True)
        with raw.cursor() as cursor:
            while True:
                cursor.execute(HOLDERS, (backend,))
                yield cursor.fetchall()
    finally:
        raw.close()


class Connection:
    """A pooled Postgres connection answering the sqlite3 calls the ledger repository makes."""

    export: Export | None = None

    def __init__(self, address: str) -> None:
        self.pool = pool(address)
        self.export = EXPORT.get()
        self._going()
        self.raw = self.pool.take(export=self.export is not None)
        if self.export is not None:
            self.export.hold(self.raw)
        self._after_commit: list[Callable[[], None]] = []
        self._hold: lock_timing.Hold | None = None

    def _going(self) -> None:
        """Refuse to start a statement once the caller of the export this connection serves hung up."""
        if self.export is not None:
            self.export.check()

    def execute(self, sql: str, parameters: tuple | Mapping = ()) -> object:
        self._going()
        if sql.startswith(UNFENCEABLE):
            raise sqlite3.OperationalError("hosted fences belong to SQLite ledger folders")
        if sql.startswith("PRAGMA"):
            return Empty()
        if sql == BEGIN_IMMEDIATE:
            return self.lock()
        with mapped():
            if sql == BEGIN:
                if self.raw.get_transaction_status() != errors().extensions.TRANSACTION_STATUS_IDLE:
                    raise sqlite3.OperationalError("cannot start a transaction within a transaction")
                sql = READ_SNAPSHOT
            cursor = self.raw.cursor()
            with lock_timing.statement(getattr(self, "_hold", None)):
                cursor.execute(translate(sql, isinstance(parameters, Mapping)), parameters)
        return cursor

    def stream(self, sql: str, parameters: tuple = ()) -> Iterator[tuple]:
        """Rows of a read the server sends STREAM_ROWS at a time, so no whole result is held here at once."""
        self._going()
        with mapped():
            cursor = self.raw.cursor(name=f"stream_{next(STREAMS)}")
            cursor.execute(translate(sql), parameters)
        while True:
            self._going()
            with mapped():
                batch = cursor.fetchmany(STREAM_ROWS)
            if not batch:
                return
            yield from batch

    def lock(self, statements: tuple = ((BEGIN_IMMEDIATE, ()),)) -> object:
        """The writer lock, asked for again after each wait the server ends at its lock timeout."""
        self._going()
        psycopg2 = errors()
        lost = psycopg2.errors.LockNotAvailable
        address = getattr(getattr(self, "pool", None), "address", None)
        with mapped():
            if self.raw.get_transaction_status() != psycopg2.extensions.TRANSACTION_STATUS_IDLE:
                raise sqlite3.OperationalError("cannot start a transaction within a transaction")
            for _ in range(LOCK_TRIES):
                cursor = self.raw.cursor()
                try:
                    self._ask(cursor, statements, address)
                    family = "ledger" if statements[-1][0] == LEDGER_ONLY else "global"
                    ledger = str(statements[-1][1][0]) if family == "ledger" else None
                    self._hold = lock_timing.begin(self.raw, application_name(), family, ledger)
                    if address:
                        lock_timing.watch(self._hold, partial(backend_look, address))
                    return cursor
                except lost:
                    self.raw.rollback()
        raise sqlite3.OperationalError(LOCK_REFUSED)

    def _ask(self, cursor: Any, statements: tuple, address: str | None) -> None:
        """Ask for the lock, marked with who asks; a wait on a pooled connection names who holds it."""
        look = partial(holders_look, address) if address else None
        with request_metrics.naming(look, lambda: self.raw.get_backend_pid()) if look else nullcontext():
            for at, (sql, parameters) in enumerate(statements):
                asked = translate(sql)
                cursor.execute(asked if at else lock_timing.marked(asked), parameters)

    def lock_ledger(self, slug: str) -> object:
        """One ledger's writer lock, shared with other ledgers' writers and excluded by every whole store writer."""
        return self.lock(((LEDGER_WRITE, ()), (LEDGER_ONLY, (slug,))))

    def executemany(self, sql: str, rows: Iterable) -> None:
        self._going()
        with mapped(), self.raw.cursor() as cursor, lock_timing.statement(getattr(self, "_hold", None)):
            errors().extras.execute_batch(cursor, translate(sql), list(rows))

    def executescript(self, script: str) -> None:
        for statement in ddl(script):
            self.execute(statement)

    def on_commit(self, operation: Callable[[], None]) -> None:
        self._after_commit.append(operation)

    def commit(self) -> None:
        self._going()
        pending, self._after_commit = self._after_commit, []
        try:
            with mapped(), request_metrics.step("commit"):
                self.raw.commit()
        except BaseException as error:
            lock_timing.failed(getattr(self, "_hold", None), error)
            raise
        hold, self._hold = getattr(self, "_hold", None), None
        lock_timing.finish(hold, "commit")
        for operation in pending:
            operation()

    def rollback(self) -> None:
        self._after_commit.clear()
        if self.export is not None and self.export.abandoned.is_set():
            return
        with mapped(), request_metrics.step("rollback"):
            self.raw.rollback()
        hold, self._hold = getattr(self, "_hold", None), None
        lock_timing.finish(hold, "rollback")

    def close(self) -> None:
        self._after_commit.clear()
        hold = getattr(self, "_hold", None)
        if self.export is None:
            self.pool.give(self.raw, hold)
        else:
            try:
                if self.export.drop(self.raw):
                    self.pool.discard(self.raw, hold)
                else:
                    self.pool.give(self.raw, hold)
            finally:
                self.pool.dismiss()
        self._hold = None

    def __enter__(self):
        return self

    def __exit__(
        self, kind: type[BaseException] | None, value: BaseException | None, traceback: TracebackType | None
    ) -> bool:
        if kind is None:
            self.commit()
        else:
            if value is not None:
                lock_timing.failed(getattr(self, "_hold", None), value)
            self.rollback()
        return False


class Database:
    def __init__(self, address: str):
        self.address = address

    @contextmanager
    def read_only(self) -> Iterator["Connection"]:
        connection = Connection(self.address)
        try:
            yield connection
        finally:
            connection.close()


class PostgresLedgerRepository(SQLiteLedgerRepository):
    adopts = False

    def __init__(self, address: str, domain: Any = None, copies: host_entries.Copies | None = None) -> None:
        super().__init__(None, domain)
        self.address = address
        self.copies = copies

    def bound(self, domain: Any) -> "PostgresLedgerRepository":
        if domain is self.domain:
            return self
        twin = PostgresLedgerRepository(self.address, domain, self.copies)
        twin._cache, twin._loads, twin._ready, twin._guard = self._cache, self._loads, self._ready, self._guard
        return twin

    def _keep(self, connection: Any, slug: str, entry: Entry, whole: bool) -> None:
        if self.copies is not None:
            connection.on_commit(partial(self.copies.run, self.copies.keep, slug, entry, whole))

    def _drop(self, connection: Any, slug: str) -> None:
        if self.copies is not None:
            connection.on_commit(partial(self.copies.purge, slug))

    def _key(self, slug):
        return self.address, slug

    @contextmanager
    def connect(self) -> Iterator[Connection]:
        with request_metrics.step("connect"):
            connection = Connection(self.address)
        try:
            yield connection
        finally:
            connection.close()

    def migrate(self) -> None:
        """Create or update the shared ledger schema and raise the writer floor; only the ledger API service runs
        it, so no client or reader takes the schema lock."""
        with self.connect() as connection:
            self._set_up(connection, self.address)

    def _reader(self):
        return self.connect()

    def now(self, connection: Any) -> int:
        return connection.execute(DATABASE_TIME).fetchone()[0]

    def token(self, slug: str) -> str | None:
        with Database(self.address).read_only() as connection:
            if connection.execute("SELECT to_regclass('ledgers')").fetchone()[0] is None:
                return None
            row = connection.execute(TOKEN, (slug,)).fetchone()
        return None if row is None else row[0]

    def _set_up(self, connection: Any, address: Any) -> None:
        with self._guard:
            if address in self._ready:
                return
            with connection:
                connection.execute(BEGIN_IMMEDIATE)
                connection.execute(SCHEMA_STATEMENTS_UNTIMED)
                connection.execute(SCHEMA_STATEMENTS_SERIAL)
                connection.executescript(
                    SCHEMA + OUTBOX_SCHEMA + hierarchy.SCHEMA + ROWS_SCHEMA + refresh.SCHEMA + FLOOR_SCHEMA
                )
                connection.execute(RAISE_FLOOR, (REQUIRED,))
                connection.execute(GUARD)
                connection.execute(GUARD_TRIGGER)
            self._ready.add(address)

    def admit(self, connection: sqlite3.Connection, state: dict[str, Any]) -> None:
        stored = connection.execute(FLOOR).fetchone()
        required = REQUIRED if stored is None else stored[0]
        if required > VERSION:
            connection.execute(MARK_REFUSED, (REFUSED_LOCK, VERSION * REFUSED_SHIFT + required))
            raise Refused(refusal(VERSION, required))
        refused = connection.execute(REFUSED_WRITERS, (REFUSED_LOCK,)).fetchall()
        if refused:
            from scripts.swarm_ledger import ledger_alerts

            before = [alert["text"] for alert in state.setdefault("alerts", [])]
            rev: int = state["_meta"]["rev"]
            at: int = self.domain.now_ms()
            for address, version, floor in refused:
                text = f"The ledger writer at {address} was refused: {refusal(version, floor)}"
                ledger_alerts.warning_raised(state, rev, at, (ledger_alerts.WRITER, text), before)

    def _write(
        self,
        connection: sqlite3.Connection,
        slug: str,
        entry: Entry,
        state: dict[str, Any],
        events: list[Any],
        prepared: hierarchy.Prepared | None = None,
    ) -> Entry:
        self.admit(connection, state)
        if prepared is None:
            return super()._write(connection, slug, entry, state, events)
        return super()._write(connection, slug, entry, state, events, prepared)

    @contextmanager
    def snapshot(self) -> Iterator[Snapshot]:
        with self.connect() as connection, connection:
            connection.execute(BEGIN)
            yield Snapshot(self, connection)
