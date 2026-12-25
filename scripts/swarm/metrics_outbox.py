import http.client
import json
import logging
import math
import os
import re
import sqlite3
import time
import urllib.parse
import urllib.request
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from scripts.swarm import timing
from scripts.swarm_ledger.storage import WalSwitch

URL_ENV = "AGENTIHOOKS_METRICS_URL"
USER_ENV = "AGENTIHOOKS_METRICS_USER"
PASSWORD_ENV = "AGENTIHOOKS_METRICS_PASSWORD"
DATABASE = "swarm"
DAY_MS = 24 * 60 * 60 * 1000
BATCH = 1000
TIMEOUT_S = 3
LOCK_TIMEOUT_S = 10
USER_HEADER = "X-ClickHouse-User"
KEY_HEADER = "X-ClickHouse-Key"
NAME = re.compile(r"[a-z][a-z0-9_]*")
BASE = (
    ("event_id", "String"),
    ("ledger", "String"),
    ("ts_ms", "Int64"),
    ("plan", "String"),
    ("phase", "String"),
    ("slice", "String"),
    ("task", "String"),
)
BASE_NAMES = tuple(name for name, _ in BASE)
RESERVED = (*BASE_NAMES, "ts")
REQUIRED = ("event_id", "ledger")
TIME_COLUMN = "ts DateTime64(3, 'UTC') DEFAULT fromUnixTimestamp64Milli(ts_ms, 'UTC')"
TIME_INDEX = "INDEX by_time ts TYPE minmax GRANULARITY 1"
SPOOL = (
    "CREATE TABLE IF NOT EXISTS spool (tbl TEXT NOT NULL, event_id TEXT NOT NULL, ts_ms INTEGER NOT NULL,"
    " row TEXT NOT NULL, shipped INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (tbl, event_id))",
    "CREATE INDEX IF NOT EXISTS spool_pending ON spool (shipped, tbl)",
    "CREATE INDEX IF NOT EXISTS spool_retention ON spool (shipped, ts_ms) WHERE shipped = 1",
    "CREATE TABLE IF NOT EXISTS flush_cursor (id INTEGER PRIMARY KEY, tbl TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS tables"
    " (name TEXT PRIMARY KEY, ddl TEXT NOT NULL, widen TEXT NOT NULL, created INTEGER NOT NULL DEFAULT 0)",
)
APPEND = "INSERT OR IGNORE INTO spool (tbl, event_id, ts_ms, row) VALUES (?, ?, ?, ?)"
REMEMBER = (
    "INSERT INTO tables (name, ddl, widen) VALUES (?, ?, ?) ON CONFLICT (name) DO UPDATE"
    " SET ddl = excluded.ddl, widen = excluded.widen, created = 0 WHERE ddl != excluded.ddl"
)
CREATED = "UPDATE tables SET created = 1 WHERE name = ?"
WAITING = (
    "SELECT DISTINCT spool.tbl, tables.ddl, tables.widen, tables.created FROM spool JOIN tables ON tables.name = spool.tbl"
    " WHERE shipped = 0 ORDER BY spool.tbl = 'ledger_snapshots',"
    " spool.tbl <= (SELECT tbl FROM flush_cursor WHERE id = 1), spool.tbl"
)
BATCH_ROWS = "SELECT event_id, row FROM spool WHERE tbl = ? AND shipped = 0 ORDER BY ts_ms, event_id LIMIT ?"
SHIPPED = "UPDATE spool SET shipped = 1 WHERE tbl = ? AND event_id = ?"
PRUNE = "DELETE FROM spool WHERE shipped = 1 AND ts_ms < ?"
RECENT = "SELECT row FROM spool WHERE tbl = ? AND ts_ms >= ? ORDER BY ts_ms, event_id"


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool) and -(2**63) <= value < 2**63


def _is_float(value):
    return (_is_int(value) or isinstance(value, float)) and math.isfinite(value)


KINDS = {"String": lambda value: isinstance(value, str), "Int64": _is_int, "Float64": _is_float}


@dataclass(frozen=True)
class Settings:
    url: str
    user: str
    password: str


@dataclass(frozen=True)
class Table:
    name: str
    columns: tuple = ()
    time_index: bool = False

    def __post_init__(self):
        names = [column for column, _ in self.columns]
        if not NAME.fullmatch(self.name):
            raise ValueError(f"metrics table name {self.name!r} is not a plain lower case name")
        for column, kind in self.columns:
            if not NAME.fullmatch(column) or column in RESERVED or kind not in KINDS:
                raise ValueError(f"metrics table {self.name} has an unsafe column {column!r} of type {kind!r}")
        if len(set(names)) != len(names):
            raise ValueError(f"metrics table {self.name} names a column twice")

    def ddl(self) -> str:
        columns = ", ".join(f"{column} {kind}" for column, kind in (*BASE, *self.columns))
        index = f", {TIME_INDEX}" if self.time_index else ""
        return (
            f"CREATE TABLE IF NOT EXISTS {DATABASE}.{self.name} ({columns}, {TIME_COLUMN}{index})"
            " ENGINE = ReplacingMergeTree ORDER BY (ledger, event_id)"
        )

    def widen(self):
        columns = ", ".join(f"ADD COLUMN IF NOT EXISTS {column} {kind}" for column, kind in (*BASE, *self.columns))
        return f"ALTER TABLE {DATABASE}.{self.name} {columns}"

    def check(self, row):
        schema = dict((*BASE, *self.columns))
        if not isinstance(row, dict) or set(row) != set(schema):
            raise ValueError(f"a {self.name} row must carry exactly the columns {sorted(schema)}")
        for column, kind in schema.items():
            if not KINDS[kind](row[column]):
                raise ValueError(f"{self.name}.{column} must be {kind}, got {row[column]!r}")
        if not all(row[column] for column in REQUIRED) or row["ts_ms"] <= 0:
            raise ValueError(f"a {self.name} row needs an event id, a ledger and a positive time")


def settings(environ):
    url, user = environ.get(URL_ENV, "").rstrip("/"), environ.get(USER_ENV)
    if not url or not user:
        return None
    return Settings(url, user, environ.get(PASSWORD_ENV, ""))


def spool_path() -> Path:
    home = Path(os.environ.get("AGENTIHOOKS_HOME") or Path.home() / ".agentihooks")
    return home / "swarm" / "metrics-outbox.sqlite"


def read_recent(name: str, now_ms: int) -> list[dict] | None:
    try:
        path = spool_path()
        if not path.exists():
            return []
        with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=LOCK_TIMEOUT_S)) as db:
            return [json.loads(row) for (row,) in db.execute(RECENT, (name, now_ms - DAY_MS))]
    except (sqlite3.Error, OSError, ValueError) as exc:
        logging.getLogger(__name__).warning("metrics history read failed: %s", exc)
        return None


def post(sink, query, body):
    try:
        request = urllib.request.Request(
            f"{sink.url}/?{urllib.parse.urlencode({'query': query})}",
            data=body,
            headers={USER_HEADER: sink.user, KEY_HEADER: sink.password},
        )
        with (
            timing.step("scripts.swarm.metrics_outbox.sink_request"),
            urllib.request.urlopen(request, timeout=TIMEOUT_S) as reply,
        ):
            return reply.status == 200
    except (OSError, ValueError, http.client.HTTPException):
        return False


class Outbox:
    def __init__(
        self,
        path: Path | str,
        sink: Settings | None,
        send: Callable[[Settings | None, str, bytes], bool] | None = None,
    ) -> None:
        self.path = Path(path)
        self.sink = sink
        self.send = send or post
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.path, timeout=LOCK_TIMEOUT_S)
        WalSwitch(self.db).turn()
        with self.db:
            for statement in SPOOL:
                self.db.execute(statement)

    def append(self, table, rows):
        for row in rows:
            table.check(row)
        with self.db:
            self.db.execute(REMEMBER, (table.name, table.ddl(), table.widen()))
            self.db.executemany(APPEND, [(table.name, row["event_id"], row["ts_ms"], json.dumps(row)) for row in rows])

    def append_many(
        self, batches: list[tuple[Table, list[dict]]], checkpoint: Callable[[sqlite3.Connection], None]
    ) -> None:
        for table, rows in batches:
            for row in rows:
                table.check(row)
        with self.db:
            for table, rows in batches:
                self.db.execute(REMEMBER, (table.name, table.ddl(), table.widen()))
                self.db.executemany(
                    APPEND, [(table.name, row["event_id"], row["ts_ms"], json.dumps(row)) for row in rows]
                )
            checkpoint(self.db)

    def flush(self, now_ms: int) -> int:
        until = time.monotonic() + 5
        waiting = self.db.execute(WAITING).fetchall()
        shipped, last = 0, None
        for name, ddl, widen, created in waiting:
            if time.monotonic() >= until:
                break
            sent, reached = self._ship(name, (ddl, widen), created, until)
            shipped += sent
            last = name
            if not reached:
                break
        with timing.step("scripts.swarm.metrics_outbox.retention"), self.db:
            if last is not None:
                self.db.execute(
                    "INSERT INTO flush_cursor VALUES (1, ?) ON CONFLICT(id) DO UPDATE SET tbl = excluded.tbl", (last,)
                )
            self.db.execute(PRUNE, (now_ms - DAY_MS,))
        return shipped

    def _ship(self, name, schema, created, until):
        if not created:
            for statement in schema:
                if time.monotonic() >= until or not self.send(self.sink, statement, b""):
                    return 0, False
            with self.db:
                self.db.execute(CREATED, (name,))
        shipped = 0
        while batch := self.db.execute(BATCH_ROWS, (name, BATCH)).fetchall():
            if time.monotonic() >= until:
                return shipped, False
            body = "\n".join(row for _, row in batch).encode()
            if not self.send(self.sink, f"INSERT INTO {DATABASE}.{name} FORMAT JSONEachRow", body):
                return shipped, False
            with self.db:
                self.db.executemany(SHIPPED, [(name, event_id) for event_id, _ in batch])
            shipped += len(batch)
        return shipped, True

    def recent(self, name, now_ms):
        return [json.loads(row) for (row,) in self.db.execute(RECENT, (name, now_ms - DAY_MS))]

    def close(self):
        self.db.close()
