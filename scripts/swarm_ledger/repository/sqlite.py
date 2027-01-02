import json
import re
import secrets
import sqlite3
import sys
import threading
import time
import weakref
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager, nullcontext, suppress
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any

from scripts.swarm_ledger import lock_timing, request_metrics

from . import artifact_files, heap, hierarchy, host_entries, live_rows, media_files, outbox, refresh, writer_copy
from .entry import Entry
from .events import append_events, read_events, trim_events, write_events
from .fragments import document
from .rows import TABLES, assemble, diff, encode, flatten, load, placed, read_rows, write_rows
from .seeds import read_seeds, sync_values, write_seeds
from .writer_copy import written

if TYPE_CHECKING:
    from .task_write import Written

SCHEMA = """
CREATE TABLE IF NOT EXISTS registry (slug TEXT, path TEXT, value TEXT, PRIMARY KEY(slug,path));
CREATE TABLE IF NOT EXISTS ledgers (slug TEXT PRIMARY KEY, revision INTEGER NOT NULL, generation INTEGER NOT NULL, token TEXT NOT NULL, summary TEXT NOT NULL, touched_at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS revisions (slug TEXT, revision TEXT, position INTEGER, PRIMARY KEY(slug,revision));
CREATE TABLE IF NOT EXISTS seed_base (slug TEXT, path TEXT, value TEXT, PRIMARY KEY(slug,path));
CREATE TABLE IF NOT EXISTS seed_deltas (slug TEXT, revision TEXT, path TEXT, value TEXT, PRIMARY KEY(slug,revision,path));
CREATE TABLE IF NOT EXISTS events (slug TEXT, key TEXT, revision INTEGER, position INTEGER, value TEXT, PRIMARY KEY(slug,key));
CREATE INDEX IF NOT EXISTS events_revision ON events(slug,revision);
CREATE INDEX IF NOT EXISTS events_position ON events(slug,position);
CREATE TABLE IF NOT EXISTS relay_journal (kind TEXT, slug TEXT, revision INTEGER, PRIMARY KEY(kind,slug,revision));
CREATE TABLE IF NOT EXISTS outbox (id TEXT PRIMARY KEY, slug TEXT NOT NULL, revision INTEGER NOT NULL, subject TEXT NOT NULL, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS outbox_sent (id TEXT PRIMARY KEY, sent_at INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS artifact_files (slug TEXT, id TEXT, data TEXT, PRIMARY KEY(slug,id));
CREATE TABLE IF NOT EXISTS media_files (slug TEXT, id TEXT, data TEXT, saved_at INTEGER, PRIMARY KEY(slug,id));
"""
ROWS_SCHEMA = "".join(
    f"CREATE TABLE IF NOT EXISTS {table} (slug TEXT, path TEXT, parent TEXT, key TEXT, "
    "position INTEGER, kind TEXT, value TEXT, PRIMARY KEY(slug,path));\n"
    for table in TABLES
)
DATABASE = "ledgers.sqlite3"
BEGIN = "BEGIN"
REGISTRY = "SELECT path,value FROM registry WHERE slug=?"
PATH_END = "\x7f"
KEYS_READ = 100
META_EVENTS = encode(["_meta", "events"])
PER_LEDGER = (*TABLES, "ledgers", "revisions", "seed_base", "seed_deltas", "events", "row_changes")
GENERATION_SHIFT = 20
CHANGES_KEPT = 256
VIEW_BUILD = threading.Lock()
BEGIN_IMMEDIATE = "BEGIN IMMEDIATE"
WAL = "PRAGMA journal_mode=WAL"
LOCKED = "database is locked"
BUSY_TIMEOUT_S = 30
WAL_RETRY_S = 0.05
STORED = "SELECT 1 FROM ledgers WHERE slug=?"
GENERATION = "SELECT generation FROM ledgers WHERE slug=?"
TOKEN = "SELECT token FROM ledgers WHERE slug=?"
TASK_REVISION = "SELECT path, value FROM fields WHERE slug=? AND path IN (?, ?)"
TASK_REVISION_PATHS = (encode(["_meta", "task_revision"]), encode(["_meta", "rev"]))
TASKS_PATH = encode(["tasks"])
TASKS_PREFIX = TASKS_PATH[:-1] + ","
SUMMARIES = "SELECT summary, generation FROM ledgers ORDER BY touched_at DESC, slug"
SLUGS = "SELECT slug FROM ledgers ORDER BY slug"
ROOT = refresh.ROOT
REGISTRY_TABLE = "registry"
UPDATE = "UPDATE ledgers SET revision=?, generation=?, summary=?, touched_at=? WHERE slug=?"
INSERT = "INSERT INTO ledgers VALUES (?, ?, ?, ?, ?, ?)"
SUMMARY_KEYS = (
    "slug",
    "title",
    "overview",
    "closed_at",
    "size",
    "open",
    "done",
    "updated_at",
    "created_at",
    "arrived_at",
)
HELD = "SELECT kind, slug, revision FROM relay_journal ORDER BY kind, slug, revision"
HOLD = "INSERT OR IGNORE INTO relay_journal VALUES (?, ?, ?)"
RELEASE = "DELETE FROM relay_journal WHERE kind=? AND slug=? AND revision BETWEEN ? AND ?"
DROP = "DELETE FROM relay_journal WHERE kind=? AND slug=?"
REGISTRIES = "SELECT slug,path,value FROM registry WHERE path=? ORDER BY slug,path"
ADD_REGISTRY = "INSERT INTO registry VALUES (?,?,?)"
DROP_REGISTRIES = "DELETE FROM registry WHERE path=?"
TABLES_SQL = "SELECT name FROM sqlite_master WHERE type='table'"
FENCES = "CREATE TABLE IF NOT EXISTS hosted_fences (slug TEXT PRIMARY KEY, destination TEXT NOT NULL)"
FENCED = "SELECT destination FROM hosted_fences WHERE slug IN (?, '*')"
UNFENCE = "DELETE FROM hosted_fences WHERE destination=?"
FROZEN = "SELECT 1 FROM hosted_fences WHERE slug='*'"
FENCE_DESTINATIONS = "SELECT destination FROM hosted_fences WHERE slug IN (?, '*') OR ?='*'"
TABLE_ID = re.compile(r"[a-z_]+\Z")
# a fenced ledger's last relay must still be able to hold its revision
UNFENCED = ("hosted_fences", "relay_journal")


class Missing(KeyError, ValueError):
    pass


def summarize(slug: str, state: dict) -> dict:
    from scripts.swarm_ledger import ledger_bin, ledger_close, ledger_size

    items = [i for i in state.get("tasks") or state.get("phases") or [] if not i.get("out_of_scope")]
    done = sum(1 for i in items if i.get("done") is True)
    meta = state.get("_meta", {})
    return {
        "slug": slug,
        "title": state.get("title") or slug,
        "overview": ledger_close.intro(state.get("overview") or ""),
        "closed_at": state.get("closed_at"),
        "size": ledger_size.size_of(state),
        "open": len(items) - done,
        "done": done,
        "updated_at": meta.get("updated_at"),
        "created_at": meta.get("created_at"),
        "finished": ledger_bin.finished(state),
    }


def scope(parts: list) -> tuple[list, str]:
    """The exact ancestor paths of `parts` and the prefix every descendant path starts with."""
    return [encode(parts[:depth]) for depth in range(len(parts) + 1)], encode(parts)[:-1] + ","


@contextmanager
def transaction(connection: Any) -> Iterator[None]:
    """One read transaction of its own on connection, which has none open."""
    with connection:
        connection.execute(BEGIN)
        yield


def stored_generation(connection: Any, slug: str) -> int:
    row = connection.execute(GENERATION, (slug,)).fetchone()
    if row is None:
        raise Missing(slug)
    return row[0]


def partial_rows(
    connection: Any, slug: str, keys: tuple[list[Any], ...], tables: tuple[str, ...] = TABLES
) -> dict[str, tuple[Any, ...]]:
    """The rows stored in tables under each key path and of every ancestor of it, by path, in one statement for each
    table and KEYS_READ keys. The lookups are joined by UNION ALL, since one WHERE with OR makes SQLite read every row
    of the ledger."""
    rows: dict[str, tuple[Any, ...]] = {}
    for start in range(0, len(keys), KEYS_READ):
        scopes = [scope(parts) for parts in keys[start : start + KEYS_READ]]
        exact = list(dict.fromkeys(path for paths, _ in scopes for path in paths))
        marks = ",".join("?" * len(exact))
        below = [value for _, prefix in scopes for value in (slug, prefix, prefix + PATH_END)]
        for table in tables:
            select = f"SELECT path, parent, key, position, kind, value FROM {table} WHERE slug=? AND path"
            query = " UNION ALL ".join([f"{select} IN ({marks})", *[f"{select} > ? AND path < ?"] * len(scopes)])
            for path, parent, key, position, kind, value in connection.execute(query, (slug, *exact, *below)):
                rows[path] = (table, parent, key, position, kind, value)
    return rows


def fetched(
    connection: Any, slug: str, keys: tuple[list[Any], ...]
) -> tuple[dict[str, tuple[Any, ...]], list[dict[str, object]] | None]:
    """The stored rows under each key path and, when they hold `_meta.events`, the event log rows, both read in the
    caller's transaction."""
    rows = partial_rows(connection, slug, keys)
    return rows, read_events(connection, slug) if META_EVENTS in rows else None


def assembled(slug: str, rows: dict[str, tuple[Any, ...]], events: list[dict[str, object]] | None) -> dict:
    """The parts `rows` hold, with `_meta.events` filled from `events`."""
    if "[]" not in rows:
        raise Missing(slug)
    state = assemble(rows)
    meta = state.get("_meta")
    if isinstance(meta, dict) and "events" in meta:
        meta["events"] = events
    return state


def key_parts(key: str) -> list:
    """`tasks`, `_meta.members` or `tasks/t1` as stored path parts."""
    name, _, item = key.partition("/")
    parts = name.split(".")
    return [*parts, ["id", item, 0]] if item else parts


@contextmanager
def read_only(directory):
    """A read only connection to the folder's database, or None when it holds none."""
    if hasattr(directory, "read_only"):
        with directory.read_only() as connection:
            yield connection
        return
    path = Path(directory) / DATABASE
    if not path.exists():
        yield None
        return
    connection = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=5)
    try:
        connection.execute("PRAGMA foreign_keys=ON")
        yield connection
    finally:
        connection.close()


def read_ledger(directory: object, slug: str, *keys: str) -> dict[str, Any] | None:
    """Named parts of a stored ledger through a read only connection, for hooks; None when it is not stored."""
    with read_only(directory) as connection:
        if connection is None:
            return None
        try:
            with connection:
                connection.execute(BEGIN)
                rows, events = fetched(connection, slug, tuple(key_parts(key) for key in keys))
        except sqlite3.OperationalError:
            return None
    try:
        return assembled(slug, rows, events)
    except Missing:
        return None


def read_registry(directory, name: str) -> dict:
    with read_only(directory) as connection:
        if connection is None:
            return {}
        try:
            return {key: json.loads(value) for key, value in connection.execute(REGISTRY, (name,))}
        except sqlite3.OperationalError:
            return {}


def read_ids(directory, slug: str, collection: str) -> tuple:
    """The ids of a stored collection in order, read from its row paths alone."""
    parent = encode([collection])
    with read_only(directory) as connection:
        if connection is None:
            return ()
        try:
            with connection:
                connection.execute(BEGIN)
                rows = [
                    row
                    for table in TABLES
                    for row in connection.execute(
                        f"SELECT position, path FROM {table} WHERE slug=? AND parent=?", (slug, parent)
                    )
                ]
        except sqlite3.OperationalError:
            return ()
    found = (json.loads(path)[1] for _, path in sorted(rows))
    return tuple(part[1] for part in found if part[0] == "id")


def read_flags(
    directory: object, slug: str, collections: tuple[str, ...], names: tuple[str, ...]
) -> dict[str, list[dict[str, object]]]:
    """Each item of the named collections with only its `names` fields, read from those rows alone.

    Every named collection maps to its items in stored order; {} when the ledger is not stored or unreadable.
    """
    with read_only(directory) as connection:
        if connection is None:
            return {}
        try:
            with connection:
                connection.execute(BEGIN)
                if connection.execute(STORED, (slug,)).fetchone() is None:
                    return {}
                return {collection: item_fields(connection, slug, collection, names) for collection in collections}
        except sqlite3.OperationalError:
            return {}


def item_fields(connection: Any, slug: str, collection: str, names: tuple[str, ...]) -> list[dict[str, object]]:
    """The `names` leaf values of each item of one stored collection, from the item rows and those leaf rows."""
    parent = encode([collection])
    prefix = scope([collection])[1]
    keys = tuple(encode(name) for name in names)
    marks = ",".join("?" * len(keys))
    positions: dict[str, int] = {}
    fields: dict[str, dict[str, object]] = {}
    for table in TABLES:
        for path, position in connection.execute(
            f"SELECT path, position FROM {table} WHERE slug=? AND parent=?", (slug, parent)
        ):
            positions[path] = position
        for owner, key, value in connection.execute(
            f"SELECT parent, key, value FROM {table} "
            f"WHERE slug=? AND path > ? AND path < ? AND kind='value' AND key IN ({marks})",
            (slug, prefix, prefix + PATH_END, *keys),
        ):
            fields.setdefault(owner, {})[json.loads(key)] = json.loads(value)
    return [fields.get(path, {}) for path in sorted(positions, key=positions.__getitem__)]


def read_slugs(directory) -> list:
    with read_only(directory) as connection:
        if connection is None:
            return []
        try:
            return [slug for (slug,) in connection.execute(SLUGS)]
        except sqlite3.OperationalError:
            return []


def read_ledgers(directory: object, *keys: str) -> dict[str, Any]:
    """One snapshot; a slug whose root row is missing is left out."""
    parts = tuple(key_parts(key) for key in keys)
    with read_only(directory) as connection:
        if connection is None:
            return {}
        try:
            with connection:
                connection.execute(BEGIN)
                stored = {slug: fetched(connection, slug, parts) for (slug,) in connection.execute(SLUGS).fetchall()}
        except sqlite3.OperationalError:
            return {}
    found: dict[str, Any] = {}
    for slug, (rows, events) in stored.items():
        with suppress(Missing):
            found[slug] = assembled(slug, rows, events)
    return found


def read_document(directory, slug: str) -> dict | None:
    """A whole stored ledger with its events, for explicit full reads such as a recall backfill."""
    with read_only(directory) as connection:
        if connection is None:
            return None
        try:
            with connection:
                connection.execute(BEGIN)
                rows = read_rows(connection, slug)
                if ROOT not in rows:
                    return None
                state = assemble(rows)
                if "events" in state["_meta"]:
                    state["_meta"]["events"] = read_events(connection, slug)
                return state
        except sqlite3.OperationalError:
            return None


def registry_rows(connection, slug: str) -> list:
    return [list(row) for row in connection.execute(REGISTRIES, (slug,))]


def without_events(state: dict) -> dict:
    """The document as its rows hold it: the event log lives in its own table."""
    return {**state, "_meta": {key: value for key, value in state["_meta"].items() if key != "events"}}


def fenced(directory: Path, slug: str) -> bool:
    """Whether the hosted migration fenced this ledger, or every ledger, in the folder's database."""
    return fence_row(directory, FENCED, (slug,))


def frozen(directory: Path) -> bool:
    return fence_row(directory, FROZEN, ())


def fence_row(directory: Path, query: str, parameters: tuple) -> bool:
    with read_only(directory) as connection:
        exists = (
            connection is not None
            and connection.execute("SELECT 1 FROM sqlite_master WHERE name='hosted_fences'").fetchone()
        )
        return bool(exists and connection.execute(query, parameters).fetchone())


class Transaction:
    """One immediate write transaction on the store, held under the core lock."""

    def __init__(self, repository: "SQLiteLedgerRepository", connection):
        self.repository, self.connection, self.written = repository, connection, {}

    def exists(self, slug: str) -> bool:
        return self.connection.execute(STORED, (slug,)).fetchone() is not None

    def entry(self, slug: str) -> Entry:
        return self.repository._entry(self.connection, slug)

    def hierarchy(self, slug: str) -> tuple[dict, set]:
        return hierarchy.stored(self.connection, slug)

    def write(self, slug: str, entry: Entry, state: dict, events: list) -> Entry:
        written = self.written[slug] = self.repository._write(self.connection, slug, entry, state, events)
        return written

    def insert(self, slug: str, state: dict, seeds: dict | None, token: str) -> None:
        self.repository._insert(self.connection, slug, state, token, seeds)

    def add_registries(self, rows: list) -> None:
        self.connection.executemany(ADD_REGISTRY, rows)

    def replace_registries(self, slug: str, rows: list) -> None:
        self.connection.execute(DROP_REGISTRIES, (slug,))
        self.add_registries(rows)

    def registries(self, slug: str) -> list:
        return registry_rows(self.connection, slug)

    def purge(self, slug: str) -> None:
        self.repository.purge(slug, self.connection)
        self.connection.execute(DROP_REGISTRIES, (slug,))

    def export(self, slug: str) -> dict:
        return self.repository._export(self.connection, slug)

    def prepare_fence(self, slug: str, destination: str) -> None:
        connection = self.connection
        connection.execute(FENCES)
        previous = connection.execute(FENCE_DESTINATIONS, (slug, slug)).fetchall()
        if any(row[0] != destination for row in previous):
            raise ValueError("ledger already has a different hosted destination")
        if slug != "*" and not self.exists(slug):
            raise ValueError("no such ledger")
        for (table,) in connection.execute(TABLES_SQL).fetchall():
            if table in UNFENCED or not TABLE_ID.fullmatch(table):
                continue
            columns = {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}
            if "slug" not in columns:
                continue
            column = "path" if table == "registry" else "slug"
            for action, reference in (("INSERT", "NEW"), ("UPDATE", "OLD"), ("DELETE", "OLD")):
                connection.execute(
                    f"CREATE TRIGGER IF NOT EXISTS hosted_{table}_{action} BEFORE {action} ON {table} "
                    f"WHEN EXISTS(SELECT 1 FROM hosted_fences WHERE slug IN ({reference}.{column}, '*')) "
                    "BEGIN SELECT RAISE(ABORT,'ledger moved to hosted service'); END"
                )

    def fence(self, slug: str, destination: str) -> None:
        self.connection.execute("INSERT OR IGNORE INTO hosted_fences VALUES (?,?)", (slug, destination))
        self.connection.commit()

    def unfence(self, destination: str) -> None:
        self.connection.execute(FENCES)
        self.connection.execute(UNFENCE, (destination,))


class Snapshot:
    """One read only snapshot of the stored folder."""

    def __init__(self, repository: "SQLiteLedgerRepository", connection):
        self.repository, self.connection = repository, connection

    def slugs(self) -> list:
        return [slug for (slug,) in self.connection.execute(SLUGS)]

    def document(self, slug: str) -> dict:
        """The ledger as its rows hold it, without its event log."""
        rows = read_rows(self.connection, slug)
        if not rows:
            raise Missing(slug)
        return assemble(rows)

    def hierarchy(self, slug: str) -> tuple[dict, set]:
        tables = {row[0] for row in self.connection.execute(TABLES_SQL)}
        nodes = (
            {
                node: (kind, parent, position)
                for node, kind, parent, position in self.connection.execute(hierarchy.NODES, (slug,))
            }
            if "work_nodes" in tables
            else {}
        )
        dependencies = (
            set(self.connection.execute(hierarchy.DEPENDENCIES, (slug,))) if "work_dependencies" in tables else set()
        )
        return nodes, dependencies

    def export(self, slug: str) -> dict:
        return self.repository._export(self.connection, slug)

    def registries(self, slug: str) -> list:
        return registry_rows(self.connection, slug)

    def token(self, slug: str) -> str | None:
        row = self.connection.execute(TOKEN, (slug,)).fetchone()
        return None if row is None else row[0]


def release_reader(held: dict, connection: sqlite3.Connection) -> None:
    held.pop(connection, None)
    connection.close()


def close_all(held: dict) -> None:
    """Close a released store's held reader connections."""
    for closing in list(held.values()):
        closing()


class WalSwitch:
    """Turns one connection's file to WAL. Every store open runs turn; only a refused switch reaches wait, which runs
    inside turn's except clause, raises any refusal other than database is locked at once and otherwise retries
    within the busy timeout while another connection holds a new file's write lock, because SQLite refuses that lock
    upgrade at once instead of calling the busy handler."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self.connection = connection

    def turn(self) -> None:
        try:
            self.connection.execute(WAL)
        except sqlite3.OperationalError:
            self.wait()

    def wait(self) -> None:
        if LOCKED not in str(sys.exception()):
            raise
        deadline = time.monotonic() + BUSY_TIMEOUT_S
        while True:
            try:
                self.connection.execute(WAL)
                return
            except sqlite3.OperationalError as error:
                if LOCKED not in str(error) or time.monotonic() >= deadline:
                    raise
            time.sleep(WAL_RETRY_S)


class SQLiteLedgerRepository:
    """The durable ledger record: one row per JSON value, written only where a mutation changed it."""

    adopts = True
    copies: host_entries.Copies | None = None

    def __init__(self, path: Path | None = None, domain=None):
        self._path = None if path is None else Path(path)
        self._domain = domain
        self.trace = None
        self._ready = set()
        self._cache = {}
        self._loads = {}
        self._guard = threading.Lock()
        self._readers = threading.local()
        self._held = {}
        weakref.finalize(self, close_all, self._held)

    @property
    def domain(self) -> Any:
        if self._domain is None:
            from scripts.swarm_ledger import ledger_core

            self._domain = ledger_core
        return self._domain

    @property
    def path(self) -> Path:
        return self._path if self._path is not None else self.domain.LEDGER_DIR / DATABASE

    @property
    def directory(self) -> Path:
        return self.path.parent

    def bound(self, domain) -> "SQLiteLedgerRepository":
        """This repository, or one sharing its cache that reads its folder and rules from another copy of the domain."""
        if domain is self.domain or self._path is not None:
            return self
        twin = SQLiteLedgerRepository(domain=domain)
        twin._cache, twin._loads, twin._ready, twin._guard = self._cache, self._loads, self._ready, self._guard
        return twin

    @contextmanager
    def connect(self):
        _, connection = self._open()
        try:
            connection.set_trace_callback(self.trace)
            yield connection
        finally:
            connection.close()

    def _open(self, **options) -> tuple:
        path = self.path
        path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(path, timeout=30, **options)
        try:
            connection.execute("PRAGMA foreign_keys=ON")
            if path not in self._ready:
                self._set_up(connection, path)
            connection.execute("PRAGMA synchronous=FULL")
        except BaseException:
            connection.close()
            raise
        return path, connection

    def _reader(self):
        held = getattr(self._readers, "held", None)
        if held is None or held[0] != self.path:
            if held is not None:
                self._held[held[1]]()
            held = self._readers.held = self._open(check_same_thread=False)
            self._held[held[1]] = weakref.finalize(threading.current_thread(), release_reader, self._held, held[1])
        held[1].set_trace_callback(self.trace)
        return nullcontext(held[1])

    def _set_up(self, connection, path: Path) -> None:
        with self._guard:
            if path in self._ready:
                return
            WalSwitch(connection).turn()
            connection.executescript(SCHEMA)
            connection.executescript(hierarchy.SCHEMA)
            connection.executescript(ROWS_SCHEMA)
            connection.executescript(refresh.SCHEMA)
            outbox.migrate(connection)
            self._ready.add(path)

    def _key(self, slug):
        return str(self.path), slug

    def _entry(self, connection: sqlite3.Connection, slug: str, reader: bool = False) -> Entry:
        """The stored ledger; a reader whose snapshot predates a cached write gets that newer committed copy. A reader
        passes a connection with no transaction open: each read runs in its own one, so none is open while it waits
        for another thread's load or builds what it fetched. A write passes the transaction it stands in."""
        reading = partial(transaction, connection) if reader else nullcontext
        with reading():
            generation = stored_generation(connection, slug)
        cached = self._cache.get(self._key(slug))
        if cached is not None and cached.generation >= generation:
            return cached
        with self._guard:
            loading = self._loads.setdefault(self._key(slug), threading.Lock())
        with request_metrics.locked(loading):
            cached = self._cache.get(self._key(slug))
            if cached is not None and cached.generation >= generation:
                return cached
            if cached is None and self.copies is not None:
                with request_metrics.step("copy_adopt"):
                    cached = self.copies.adopt(slug, generation)
            found = events = None
            with reading():
                if reader:
                    generation = stored_generation(connection, slug)
                with request_metrics.step("copy_refresh"):
                    state, writer = self._refreshed(connection, slug, cached, generation)
                if state is None:
                    with request_metrics.step("copy_load"):
                        found, events = load(connection, slug), read_events(connection, slug)
                elif "events" in state["_meta"]:
                    events = read_events(connection, slug, state["_meta"]["events"])
            whole = found is not None
            with request_metrics.step("copy_document"):
                if found is not None:
                    state = placed(found)
                    found = None
                if "events" in state["_meta"]:
                    state["_meta"] = {**state["_meta"], "events": events}
                fragments = document(state, None if whole else cached.fragments)
                entry = Entry(generation, None, fragments.value, fragments, writer)
                self._remember(slug, entry)
                self._keep(connection, slug, entry, whole)
        if whole:
            heap.release()
        return entry

    def _keep(self, connection: sqlite3.Connection, slug: str, entry: Entry, whole: bool) -> None:
        if self.copies is not None:
            self.copies.keep(slug, entry, whole)

    def _drop(self, connection: sqlite3.Connection, slug: str) -> None:
        if self.copies is not None:
            self.copies.drop(slug)

    def _refreshed(self, connection, slug: str, cached: Entry | None, generation: int) -> tuple:
        if cached is None:
            return None, None
        paths = refresh.changed_paths(connection, slug, cached.generation, generation, CHANGES_KEPT)
        return (None, None) if paths is None else writer_copy.refreshed(connection, slug, cached, paths)

    def _remember(self, slug: str, entry: Entry) -> None:
        """Cache entry over an older one, or over one of its generation that a reader loaded with no writer copy."""
        with self._guard:
            current = self._cache.get(self._key(slug))
            if (
                current is None
                or current.generation < entry.generation
                or (current.generation == entry.generation and current.unready and entry.writer is not None)
            ):
                self._cache[self._key(slug)] = entry

    def forget(self) -> int:
        """Drop every cached ledger copy in place, for the twins sharing this cache too, and return how many were
        dropped; the next read of a ledger loads it again."""
        with self._guard:
            dropped = len(self._cache)
            self._cache.clear()
        return dropped

    def _cached(self) -> dict:
        with self._guard:
            return {key[1]: entry for key, entry in self._cache.items() if key[0] == str(self.path)}

    def generations(self) -> dict:
        """{slug: generation} of every cached ledger."""
        return {slug: entry.generation for slug, entry in self._cached().items()}

    def carry(self, since: dict) -> dict:
        """{slug: [generation, text]} of the cached ledgers whose generation moved past since."""
        return {
            slug: [entry.generation, entry.text]
            for slug, entry in self._cached().items()
            if since.get(slug) != entry.generation
        }

    def adopt_carried(self, carried: dict) -> None:
        """Cache the committed copies another process carried over, unless a copy at least as new is already cached."""
        held = self.generations()
        for slug, (generation, text) in carried.items():
            if slug not in held or held[slug] < generation:
                fragments = document(json.loads(text))
                self._remember(slug, Entry(generation, None, fragments.value, fragments))

    def _adopt(self, slug: str | None = None) -> None:
        from . import legacy

        legacy.adopt(self, slug)

    def exists(self, slug: str) -> bool:
        self._adopt(slug)
        with self._reader() as connection:
            return connection.execute(STORED, (slug,)).fetchone() is not None

    def get_document(self, slug: str) -> dict:
        self._adopt(slug)
        with self.connect() as connection, connection:
            return self._entry(connection, slug, reader=True).mutable()

    def current(self, slug: str) -> Entry:
        """The stored entry: its generation, text and a parsed copy that callers only read."""
        self._adopt(slug)
        with self.connect() as connection, connection:
            return self._entry(connection, slug, reader=True)

    def encoded_view(self, slug: str, view: Callable[[dict[str, Any]], str | bytes]) -> str | bytes:
        """view(state) of the stored ledger, built once per generation and keyed by view, so view is a module
        level function that never changes the state it reads. Builds run one at a time under VIEW_BUILD, since each
        holds a whole encoded copy of a ledger, so a view must not call encoded_view."""
        self._adopt(slug)
        with self.connect() as connection, connection:
            entry = self._entry(connection, slug, reader=True)
        if view not in entry.views:
            with VIEW_BUILD:
                if view not in entry.views:
                    entry.views[view] = view(entry.state)
                    heap.release()
        return entry.views[view]

    def export_since(
        self,
        slug: str,
        since: int,
        view: Callable[..., Any],
        changes: Callable[..., Any],
        parts: tuple[str, ...] = (),
        scope: live_rows.Scope | None = None,
    ) -> tuple[int, str | bytes]:
        """(generation, text) of the stored ledger: changes(state, paths, parts) when the database recorded every
        row change after generation since, else view(fragments, parts) of the stored ledger, built once per part
        set as encoded_view builds."""
        self._adopt(slug)
        with self.connect() as connection, connection:
            entry = self._entry(connection, slug, reader=True)
            paths = (
                refresh.changed_paths(connection, slug, since, entry.generation, CHANGES_KEPT)
                if 0 < since <= entry.generation
                else None
            )
        scoped = () if scope is None else (self._answer(entry, scope),)
        text = None if paths is None else changes(entry.state, paths, parts, *scoped)
        if text is not None:
            return entry.generation, text
        key = (view, parts, scope)
        if key not in entry.views:
            with VIEW_BUILD:
                if key not in entry.views:
                    entry.views[key] = view(entry.fragments, parts, *scoped)
                    heap.release()
        return entry.generation, entry.views[key]

    def _answer(self, entry: Entry, scope: live_rows.Scope) -> live_rows.Answer:
        views: dict[Any, Any] = entry.views  # pyright: ignore[reportUnknownMemberType]
        key = (live_rows.answer, scope)
        if key not in views:
            with VIEW_BUILD:
                if key not in views:
                    views[key] = live_rows.answer(entry.state, scope)  # pyright: ignore[reportUnknownArgumentType]
        return views[key]

    def read(self, slug: str, *keys: str) -> dict:
        """Only the named parts of a ledger, such as `overview`, `_meta.members` or `tasks/t1`."""
        self._adopt(slug)
        with self.connect() as connection, connection:
            connection.execute(BEGIN)
            rows, events = fetched(connection, slug, tuple(key_parts(key) for key in keys))
        return assembled(slug, rows, events)

    def token(self, slug: str) -> str | None:
        self._adopt(slug)
        with self._reader() as connection:
            row = connection.execute(TOKEN, (slug,)).fetchone()
        return None if row is None else row[0]

    def generation(self, slug: str) -> int:
        """The ledger's stored generation, read without loading its rows."""
        self._adopt(slug)
        with self._reader() as connection:
            return stored_generation(connection, slug)

    def touched_parts(self, slug: str, since: int) -> tuple[int, set[str] | None]:
        """The ledger's generation and the top level parts written after generation since, those of `_meta` by their own
        names; None in place of the parts when the change log does not tell."""
        self._adopt(slug)
        with self._reader() as connection, connection:
            connection.execute(BEGIN)
            row = connection.execute(GENERATION, (slug,)).fetchone()
            if row is None:
                raise Missing(slug)
            if row[0] == since:
                return since, set()
            known = since < row[0]
            paths = refresh.changed_paths(connection, slug, since, row[0], CHANGES_KEPT) if known else None
        return row[0], None if paths is None else refresh.part_names(paths)

    def refreshed_part(
        self, slug: str, key: str, since: int, old: dict[str, Any] | list[Any]
    ) -> dict[str, Any] | list[Any] | None:
        """The part key names as stored now, from the value old it held at generation since and the rows written after
        it; None when it must be read whole."""
        path = encode(key_parts(key))
        with self._reader() as connection, connection:
            connection.execute(BEGIN)
            newest = stored_generation(connection, slug)
            paths = refresh.changed_paths(connection, slug, since, newest, CHANGES_KEPT)
            if not paths or refresh.part_names(paths) is None:
                return None
            reached = refresh.beneath(paths, path)
            if not reached:
                return None
            with suppress(KeyError):
                return refresh.reused(connection, slug, path, "array" if type(old) is list else "object", old, reached)
        return None

    def task_rows(self, slug: str, since: tuple[Any, ...] | None = None) -> tuple[Any, ...]:
        """(generation, `_meta` task revision fields, task rows) as stored now, reusing each row of since that no
        write reached; since is a tuple this returned earlier."""
        self._adopt(slug)
        with self._reader() as connection, connection:
            connection.execute(BEGIN)
            row = connection.execute(GENERATION, (slug,)).fetchone()
            if row is None:
                raise Missing(slug)
            if since is not None and since[0] == row[0]:
                return since
            values = dict(connection.execute(TASK_REVISION, (slug, *TASK_REVISION_PATHS)))
            meta = {json.loads(path)[1]: json.loads(value) for path, value in values.items()}
            cached = self._cache.get(self._key(slug))
            if cached is not None and cached.generation == row[0]:
                return row[0], meta, cached.state.get("tasks") or []
            paths = None
            if since is not None and since[0] < row[0]:
                paths = refresh.changed_paths(connection, slug, since[0], row[0], CHANGES_KEPT)
            if paths is not None:
                dirty = {path for path in paths if path == TASKS_PATH or path.startswith(TASKS_PREFIX)}
                if not dirty:
                    return row[0], meta, since[2]
                with suppress(KeyError):
                    rows = refresh.rebuilt(connection, slug, TASKS_PATH, since[2], dirty)
                    if rows is None:
                        built = refresh.build(connection, slug, TASKS_PATH, since[2], refresh.touched(dirty))
                        rows = [item for _, item in built]
                    return row[0], meta, rows
            stored, events = fetched(connection, slug, (["tasks"],))
        return row[0], meta, assembled(slug, stored, events).get("tasks") or []

    def _prepare(self, slug: str) -> hierarchy.Prepared:
        remaining = 3
        while True:
            remaining -= 1
            cached: Entry | None = self._cache.get(self._key(slug))
            lent = cached is not None and cached.out
            entry = self.current(slug)
            if not lent:
                entry.prepare()
            with self.connect() as connection, transaction(connection):
                generation = stored_generation(connection, slug)
                if entry.generation == generation or not remaining:
                    return hierarchy.Prepared(generation, hierarchy.stored(connection, slug))

    def apply_ops(
        self,
        slug: str,
        changes: list | None = None,
        ops: list | None = None,
        gate: Any = None,
        *,
        copy_state: bool = True,
    ) -> tuple[dict, list]:
        from . import mutation

        self._adopt(slug)
        prepared = self._prepare(slug)
        lock, kinds = self.domain.LOCK.ledger(slug), [op.get("op") for op in ops or [] if isinstance(op, dict)]
        with ExitStack() as loan:
            with (
                lock_timing.named("apply_ops", *kinds),
                request_metrics.locked(lock),
                self.connect() as connection,
            ):
                with connection:
                    request_metrics.begin_ledger(connection, slug, BEGIN_IMMEDIATE)
                    with request_metrics.step("apply_locked"):
                        entry = self._entry(connection, slug)
                        state = loan.enter_context(entry.lent())
                        lock_timing.operation("apply_ops", kinds)
                        with request_metrics.step("mutation_apply"):
                            rejected, ctx = mutation.apply(slug, state, self.domain, changes, ops, gate)
                        written = self._write(
                            connection, slug, entry, state, ctx.events if ctx.changed else [], prepared
                        )
                artifact_files.drop(slug, ctx.unstored)
                media_files.drop(slug, ctx.unstored)
            with request_metrics.step("writer_prepare"):
                written.prepare()
            self._remember(slug, written)
        return (written.mutable() if copy_state else written.state), rejected

    def _write(
        self,
        connection: sqlite3.Connection,
        slug: str,
        entry: Entry,
        state: dict[str, Any],
        events: list[Any],
        prepared: hierarchy.Prepared | None = None,
    ) -> Entry:
        meta, previous = state["_meta"], entry.state["_meta"]
        bindings: list[Callable[[], None]] = []
        meta["task_revision"] = (
            meta["rev"]
            if state.get("tasks", []) != entry.state.get("tasks", [])
            else previous.get("task_revision", previous["rev"])
        )
        with request_metrics.step("fragments"):
            fragments, writer = written(state, entry.fragments, bindings)
        state = fragments.value
        with request_metrics.step("row_diff"):
            before, after = diff(*(without_events(value) for value in (entry.state, state)))
        with request_metrics.step("row_write"):
            paths = write_rows(connection, slug, before, after)
        with request_metrics.step("hierarchy_sync"):
            relations = prepared.rows if prepared is not None and prepared.generation == entry.generation else None
            same = all(state.get(name) is entry.state.get(name) for name in hierarchy.KINDS)
            derived = hierarchy.sync(connection, slug, state, relations, entry.relations if same else None)
        kept = len(state["_meta"].get("events", []))
        with request_metrics.step("event_append"):
            append_events(connection, slug, events, kept)
            if not events and "events" in state["_meta"]:
                trim_events(connection, slug, kept)
        with request_metrics.step("outbox_write"):
            outbox.write(connection, slug, state["_meta"]["rev"], entry.state, state)
        generation = entry.generation + 1
        with request_metrics.step("refresh_record"):
            refresh.record(connection, slug, generation, paths, CHANGES_KEPT)
        connection.execute(
            UPDATE,
            (state["_meta"]["rev"], generation, encode(summarize(slug, state)), self.domain.now_ms(), slug),
        )
        return Entry(generation, None, state, fragments, writer, bindings, derived)

    def admit(self, connection: sqlite3.Connection, state: dict[str, Any]) -> None:
        """Refuse or annotate a write before its rows are stored; a SQLite store admits every writer."""

    def apply_task_update(self, slug: str, op: dict[str, Any], gate: Any = None) -> "Written | None":
        """Apply one guarded claim shaped task update on the task's own stored rows and return the touched row and the
        new revision; None, with nothing written, when the update needs the whole ledger write. The alerts and the
        operation records are read before the lock, on a connection closed before the write opens its own."""
        from . import task_write

        self._adopt(slug)
        with request_metrics.step("bulk_read"), self.connect() as connection, transaction(connection):
            ahead = task_write.bulk(connection, slug)
        lock: Any = self.domain.LOCK.ledger(slug)  # pyright: ignore[reportUnknownMemberType]
        with (
            lock_timing.named("apply_task_update", op.get("op")),
            request_metrics.locked(lock),
            self.connect() as connection,
        ):
            held: Any = connection
            with held:
                request_metrics.begin_ledger(held, slug, BEGIN_IMMEDIATE)
                lock_timing.operation("apply_task_update", (op.get("op"),))
                with request_metrics.step("apply_locked"):
                    return task_write.update(self, held, slug, op, gate, ahead)

    def expire_alerts(self, slug: str) -> bool:
        """End the alerts past their hour on their own stored rows; False, with nothing written, when the ledger needs
        the whole write."""
        from . import alert_write

        self._adopt(slug)
        lock: Any = self.domain.LOCK.ledger(slug)  # pyright: ignore[reportUnknownMemberType]
        with lock_timing.named("expire_alerts"), request_metrics.locked(lock), self.connect() as connection:
            held: Any = connection
            with held:
                request_metrics.begin_ledger(held, slug, BEGIN_IMMEDIATE)
                with request_metrics.step("apply_locked"):
                    return alert_write.expire(self, held, slug)

    def event_log(self, connection: Any, slug: str) -> list[dict[str, object]]:
        """The stored event log as the open write transaction sees it."""
        cached, generation = self._cache.get(self._key(slug)), stored_generation(connection, slug)
        if cached is None or cached.generation > generation:
            return read_events(connection, slug)
        written = refresh.changed_paths(connection, slug, cached.generation, generation, CHANGES_KEPT)
        return read_events(connection, slug, None if written is None else cached.state["_meta"].get("events"))

    def _insert(self, connection, slug: str, state: dict, token: str, seeds: dict | None = None) -> None:
        previous = connection.execute(GENERATION, (slug,)).fetchone()
        now = self.domain.now_ms()
        generation = now << GENERATION_SHIFT if previous is None else max(now << GENERATION_SHIFT, previous[0] + 1)
        before = {} if previous is None else self._entry(connection, slug).state
        for table in PER_LEDGER:
            connection.execute(f"DELETE FROM {table} WHERE slug=?", (slug,))
        stored = {**state, "_meta": {**state["_meta"]}}
        events = stored["_meta"].get("events", [])
        if "events" in stored["_meta"]:
            stored["_meta"]["events"] = []
        write_rows(connection, slug, {}, flatten(stored))
        write_events(connection, slug, events)
        write_seeds(connection, slug, seeds or {})
        outbox.write(connection, slug, state["_meta"]["rev"], before, state)
        connection.execute(
            INSERT,
            (
                slug,
                state["_meta"]["rev"],
                generation,
                token,
                encode(summarize(slug, state)),
                now,
            ),
        )
        hierarchy.sync(connection, slug, state)
        self._cache.pop(self._key(slug), None)

    def create_document(
        self, slug: str, doc: dict, meta: dict, token: str | None = None, replace: bool = False
    ) -> bool:
        """Store a ledger built from content: its first sync derives priorities, notifications and rev 1."""
        from . import mutation

        with (
            lock_timing.named("create_document"),
            request_metrics.locked(self.domain.LOCK),
            self.connect() as connection,
            connection,
        ):
            request_metrics.begin(connection, BEGIN_IMMEDIATE)
            if not replace and connection.execute(STORED, (slug,)).fetchone():
                return False
            state = {**doc, "_meta": meta}
            mutation.apply(slug, state, self.domain, created=True)
            self._insert(connection, slug, state, token or secrets.token_urlsafe(24))
            return True

    def import_document(self, slug: str, state: dict, token: str | None = None, replace: bool = False) -> None:
        """Store an exported or legacy document as it is, then prove its export equals it."""
        stored = json.loads(encode(state))
        seeds = stored["_meta"].get("seeds")
        if seeds is not None:
            stored["_meta"]["seeds"] = {}
        with (
            lock_timing.named("import_document"),
            request_metrics.locked(self.domain.LOCK),
            self.connect() as connection,
            connection,
        ):
            request_metrics.begin(connection, BEGIN_IMMEDIATE)
            if not replace and connection.execute(STORED, (slug,)).fetchone():
                raise ValueError(f"ledger {slug} exists; import refuses to replace it")
            self._insert(connection, slug, stored, token or secrets.token_urlsafe(24), seeds)
            if self._export(connection, slug) != json.loads(encode(state)):
                self._cache.pop(self._key(slug), None)
                raise ValueError(f"imported ledger {slug} does not export to its source document")

    def _export(self, connection, slug: str) -> dict:
        state = json.loads(self._entry(connection, slug).text)
        if "seeds" in state["_meta"]:
            state["_meta"]["seeds"] = read_seeds(connection, slug)
        return state

    def export_document(self, slug: str) -> dict:
        """The complete stored document, seeds included: the explicit interchange read."""
        self._adopt(slug)
        with self.connect() as connection, connection:
            connection.execute(BEGIN)
            return self._export(connection, slug)

    def rebuild(self, slug: str) -> dict:
        self._adopt(slug)
        with (
            lock_timing.named("rebuild"),
            request_metrics.locked(self.domain.LOCK),
            self.connect() as connection,
            connection,
        ):
            request_metrics.begin(connection, BEGIN_IMMEDIATE)
            return hierarchy.rebuild(connection, slug, self._entry(connection, slug).state)

    def nodes(self, slug: str, read: str, node: str | None = None) -> list:
        """Hierarchy rows: `children`, `ancestors`, `subtree` or `dependents` of a node, or of the ledger root."""
        self._adopt(slug)
        with self.connect() as connection, connection:
            connection.execute(BEGIN)
            return hierarchy.read(connection, slug, read, node)

    def summaries(self, connection: Any = None) -> list[dict[str, Any]]:
        """Every stored ledger's summary with its bin facts, newest write first."""
        if connection is None:
            self._adopt()
            with self.connect() as connection:
                return self.summaries(connection)
        return [
            {"created_at": None, **json.loads(summary), "arrived_at": generation >> GENERATION_SHIFT}
            for summary, generation in connection.execute(SUMMARIES)
        ]

    def now(self, connection: Any) -> int:
        """The time of the store in epoch milliseconds."""
        return self.domain.now_ms()

    def list_summaries(self) -> list:
        return [{key: summary[key] for key in SUMMARY_KEYS} for summary in self.summaries()]

    def purge(self, slug: str, connection: sqlite3.Connection) -> None:
        if connection.execute(STORED, (slug,)).fetchone():
            before = self._entry(connection, slug).state
            outbox.write(connection, slug, before["_meta"]["rev"], before, {})
        for table in (*PER_LEDGER, artifact_files.TABLE, media_files.TABLE, "relay_journal"):
            connection.execute(f"DELETE FROM {table} WHERE slug=?", (slug,))
        self._cache.pop(self._key(slug), None)
        self._drop(connection, slug)

    def registry(self, name: str, connection) -> dict:
        return {key: json.loads(value) for key, value in connection.execute(REGISTRY, (name,))}

    def save_registry(self, connection, name: str, entries: dict) -> None:
        sync_values(connection, REGISTRY_TABLE, name, {key: encode(value) for key, value in entries.items()})

    def create(self, slug: str, content: dict, size: str = "small") -> bool:
        from . import legacy

        return legacy.create(self, slug, content, size)

    def delete(self, slug: str, now: int | None = None) -> None:
        from . import bin_storage

        bin_storage.delete(slug, now)

    def restore(self, slug: str, now: int | None = None) -> bool:
        from . import bin_storage

        return bin_storage.restore(slug, now)

    @contextmanager
    def transaction(self) -> Iterator[Transaction]:
        """One immediate write transaction under the core lock; entries it wrote are cached once it commits."""
        with lock_timing.named("transaction"), request_metrics.locked(self.domain.LOCK), self.connect() as connection:
            with connection:
                request_metrics.begin(connection, BEGIN_IMMEDIATE)
                transaction = Transaction(self, connection)
                yield transaction
        for slug, entry in transaction.written.items():
            entry.prepare()
            self._remember(slug, entry)

    @contextmanager
    def snapshot(self):
        """One read only snapshot of the stored folder, or None when it holds no database."""
        with read_only(self.directory) as connection:
            if connection is None:
                yield None
                return
            connection.execute(BEGIN)
            yield Snapshot(self, connection)

    def held_revisions(self) -> dict:
        """{kind: {slug: [revisions]}} the inbox could not take; kept on disk because Redis is what was down."""
        held = {}
        with self.connect() as connection:
            for kind, slug, revision in connection.execute(HELD):
                held.setdefault(kind, {}).setdefault(slug, []).append(revision)
        return held

    def hold_revision(self, kind: str, slug: str, revision: int) -> None:
        with self.connect() as connection, connection:
            request_metrics.begin(connection, BEGIN_IMMEDIATE)
            connection.execute(HOLD, (kind, slug, revision))

    def release_revisions(self, kind: str, slug: str, since: int, revision: int) -> None:
        with self.connect() as connection, connection:
            request_metrics.begin(connection, BEGIN_IMMEDIATE)
            connection.execute(RELEASE, (kind, slug, since, revision))

    def drop_revisions(self, kind: str, slug: str) -> None:
        with self.connect() as connection, connection:
            request_metrics.begin(connection, BEGIN_IMMEDIATE)
            connection.execute(DROP, (kind, slug))


def old_row_without_created_at(folder: Path) -> list[dict[str, Any]]:
    """Insert one ledger summary row with no ``created_at`` into a fresh database under ``folder`` and list every
    stored summary, so a caller can prove an old row without it is still listed, with ``created_at`` None."""
    summary = {key: None for key in SUMMARY_KEYS if key not in ("created_at", "arrived_at")}
    repository = SQLiteLedgerRepository(folder / DATABASE)
    with repository.connect() as connection, connection:
        connection.execute(INSERT, ("old", 1, 1, "", json.dumps(summary), 1))
    return repository.list_summaries()
