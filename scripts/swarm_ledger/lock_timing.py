import gc
import inspect
import json
import logging
import os
import threading
import time
from collections import Counter
from collections.abc import Callable, Generator, Iterable
from contextlib import closing, contextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from types import FrameType
from typing import Any
from zlib import crc32


@dataclass(frozen=True)
class Stamp:
    wall: float
    cpu: float
    queued: float | None
    at: str


class Collected(threading.local):
    """The collections this thread ran since it was first seen: count and seconds for each generation."""

    def __init__(self) -> None:
        self.since: float | None = None
        self.done: dict[int, tuple[int, float]] = {}


COLLECTED = Collected()


def collection(moment: str, info: dict[str, int]) -> None:
    with suppress(Exception):
        since, COLLECTED.since = COLLECTED.since, None
        if moment == "start":
            COLLECTED.since = time.perf_counter()
        elif since is not None:
            count, took = COLLECTED.done.get(info["generation"], (0, 0.0))
            COLLECTED.done[info["generation"]] = (count + 1, took + time.perf_counter() - since)


gc.callbacks.append(collection)


@dataclass
class Hold:
    started: Stamp
    backend_pid: int
    application: str
    family: str
    ledger: str | None
    process_id: int = field(default_factory=os.getpid)
    native_thread_id: int = field(default_factory=threading.get_native_id)
    operation: str = "unknown"
    finished: bool = False
    phases: dict[str, dict[str, float]] = field(default_factory=dict)
    thread_name: str = field(default_factory=lambda: threading.current_thread().name)
    caller: str = "unknown"
    operations: dict[str, int] = field(default_factory=dict)
    exception: str | None = None
    phase: str = "unnamed"
    statements: dict[str, dict[str, float]] = field(default_factory=dict)
    backend: dict[str, Any] | None = None
    ended: threading.Event = field(default_factory=threading.Event, repr=False)
    watcher: threading.Thread | None = None
    collected: dict[int, tuple[int, float]] = field(default_factory=lambda: COLLECTED.done, repr=False)
    collected_before: dict[int, tuple[int, float]] = field(default_factory=lambda: dict(COLLECTED.done), repr=False)

    def collections(self) -> dict[int, dict[str, float]]:
        """What the collector did since the hold began, in the thread that began it. Read from a copy, as a collection
        can run between two steps of this very loop."""
        found: dict[int, dict[str, float]] = {}
        for generation, (count, took) in dict(self.collected).items():
            count_before, took_before = self.collected_before.get(generation, (0, 0.0))
            if count > count_before:
                found[generation] = {"count": count - count_before, "wall_ms": (took - took_before) * 1000}
        return found


CURRENT: ContextVar[Hold | None] = ContextVar("ledger_lock_hold", default=None)
LOOK_AFTER_S = 2.0
LOOKING = threading.Lock()
NAME_AFTER_S = 0.5
NAME_EVERY_S = 0.1
NAMING = threading.Lock()
NAMES_KEPT = 4
HOLDERS_KEPT = 20
PROCESS_MARK = 0x4C485052
NAME_MARK = 0x4C484F50
WRITES = (
    "apply_ops",
    "apply_task_update",
    "bin",
    "create_document",
    "expire_alerts",
    "import_document",
    "media",
    "rebuild",
    "transaction",
)
NAMED: ContextVar[tuple[str, ...] | None] = ContextVar("ledger_lock_names", default=None)
Rows = list[tuple[Any, ...]]


def sample() -> Stamp:
    queued = None
    try:
        value = int(Path("/proc/thread-self/schedstat").read_text().split()[1])
        if value >= 0:
            queued = value / 1_000_000_000
    except (OSError, ValueError, IndexError):
        pass
    return Stamp(time.perf_counter(), time.thread_time(), queued, datetime.now(UTC).isoformat())


def begin(raw: Any, application: str, family: str, ledger: str | None) -> Hold | None:
    try:
        started = sample()
        hold = Hold(started, raw.get_backend_pid(), application, family, ledger)
        CURRENT.set(hold)
        return hold
    except Exception:
        return None


def kinds_known() -> set[str]:
    """The operation kinds a log line may name; any other text could be a payload."""
    from scripts.swarm_ledger import ledger_core

    return {
        "add",
        "edit",
        "delete",
        "clear",
        *ledger_core.SYNC_KINDS,
        *ledger_core.EXTENSION_OPS,
        *ledger_core.AGENT_OPS,
        *ledger_core.ARTIFACT_OPS,
    }


def operation(name: str, kinds: Iterable[object] = ()) -> None:
    hold = CURRENT.get()
    if hold is None:
        return
    hold.operation = name
    try:
        known = kinds_known()
        hold.operations = dict(
            Counter(kind if isinstance(kind, str) and kind in known else "unknown" for kind in kinds)
        )
        frame: FrameType | None = inspect.currentframe()
        while frame is not None:
            module = frame.f_globals.get("__name__", "")
            if module.startswith("scripts.hub."):
                hold.caller = f"{module}.{frame.f_code.co_qualname}"
                break
            if hold.caller == "unknown" and not module.startswith(("scripts.swarm_ledger", "contextlib")):
                hold.caller = f"{module}.{frame.f_code.co_qualname}"
            frame = frame.f_back
    except Exception:
        pass


def failed(hold: Hold | None, error: BaseException) -> None:
    if hold is not None and hold.exception is None:
        hold.exception = f"{type(error).__module__}.{type(error).__qualname__}"


def phase(hold: Hold | None, name: str, wall: float, cpu: float) -> None:
    if hold is not None:
        values = hold.phases.setdefault(name, {"wall_ms": 0.0, "cpu_ms": 0.0})
        values["wall_ms"] += wall * 1000
        values["cpu_ms"] += cpu * 1000


def entered(hold: Hold | None, name: str) -> str:
    """Name the phase the hold is in now and return the one it was in."""
    if hold is None:
        return name
    before, hold.phase = hold.phase, name
    return before


@contextmanager
def statement(hold: Hold | None) -> Generator[None]:
    """Count one database statement and its time for the phase the hold is in."""
    if hold is None:
        yield
        return
    since = time.perf_counter()
    try:
        yield
    finally:
        took = (time.perf_counter() - since) * 1000
        counted = hold.statements.setdefault(hold.phase, {"count": 0, "wall_ms": 0.0, "longest_ms": 0.0})
        counted["count"] += 1
        counted["wall_ms"] += took
        counted["longest_ms"] = max(counted["longest_ms"], took)


def watch(hold: Hold | None, look: Callable[[int], dict[str, Any]]) -> None:
    """Once the hold is LOOK_AFTER_S old, keep what ``look`` reads of its own database backend. One look for one hold,
    one at a time in this process, and none for a hold that ended before."""
    if hold is None:
        return
    with suppress(Exception):
        hold.watcher = threading.Thread(target=_look, args=(hold, look), name="ledger-hold-look", daemon=True)
        hold.watcher.start()


def _look(hold: Hold, look: Callable[[int], dict[str, Any]]) -> None:
    if hold.ended.wait(LOOK_AFTER_S) or not LOOKING.acquire(blocking=False):
        return
    try:
        at = {"phase": hold.phase, "held_ms": (time.perf_counter() - hold.started.wall) * 1000}
        hold.backend = {**at, "failed": "unanswered"}
        try:
            seen = look(hold.backend_pid)
        except Exception as error:
            seen = {"failed": type(error).__name__}
        hold.backend = {**at, **seen}
    finally:
        LOOKING.release()


def emit(record: dict[str, Any]) -> None:
    logging.getLogger(__name__).warning("ledger-lock %s", json.dumps(record, separators=(",", ":")))


def finish(hold: Hold | None, outcome: str) -> None:
    if hold is None or hold.finished:
        return
    hold.finished = True
    hold.ended.set()
    if CURRENT.get() is hold:
        CURRENT.set(None)
    try:
        end = sample()
        wall = end.wall - hold.started.wall
        if wall <= 0.5:
            return
        cpu = end.cpu - hold.started.cpu
        queued = (
            end.queued - hold.started.queued
            if end.queued is not None and hold.started.queued is not None and end.queued >= hold.started.queued
            else None
        )
        emit(
            {
                "acquired_at": hold.started.at,
                "released_at": end.at,
                "process_id": hold.process_id,
                "native_thread_id": hold.native_thread_id,
                "backend_pid": hold.backend_pid,
                "application": hold.application,
                "family": hold.family,
                "ledger": hold.ledger,
                "operation": hold.operation,
                "thread_name": hold.thread_name,
                "caller": hold.caller,
                "operations": hold.operations,
                "exception": hold.exception,
                "outcome": outcome,
                "wall_ms": wall * 1000,
                "cpu_ms": cpu * 1000,
                "scheduler_wait_ms": queued * 1000 if queued is not None else None,
                "other_wait_ms": max(0.0, wall - cpu - queued) * 1000 if queued is not None else None,
                "phases": hold.phases,
                "statements": hold.statements,
                "collections": hold.collections(),
                "backend": hold.backend,
            }
        )
    except Exception:
        pass


@contextmanager
def named(*names: object) -> Generator[None]:
    """Name the write that takes ledger locks inside, by the operation names the ledger knows and no other text."""
    known = {*WRITES, *kinds_known()}
    found = dict.fromkeys(name for name in names if isinstance(name, str) and name in known)
    token = NAMED.set(tuple(found)[:NAMES_KEPT])
    try:
        yield
    finally:
        NAMED.reset(token)


@dataclass(eq=False)
class Holder:
    """One hold of the lock inside this process."""

    names: tuple[str, ...] = field(default_factory=lambda: NAMED.get() or ())
    thread: str = field(default_factory=lambda: threading.current_thread().name)


class Queue:
    """The holders one wait inside this process stood behind, noted each time the waiter wakes."""

    def __init__(self) -> None:
        self.since = time.perf_counter()
        self.seen: list[dict[str, Any]] = []
        self.last: Holder | None = None

    def behind(self, holder: Holder | None) -> None:
        at = round((time.perf_counter() - self.since) * 1000)
        if self.last is not None:
            self.seen[-1]["to_ms"] = at
        if holder is not None and holder is not self.last:
            self.seen.append(
                {
                    "where": "this process",
                    "process": os.getpid(),
                    "thread": holder.thread,
                    "operation": " ".join(holder.names) or "unknown",
                    "from_ms": at,
                    "to_ms": at,
                }
            )
        self.last = holder


def code(name: str) -> int:
    return crc32(name.encode())


def marked(statement: str) -> str:
    """The lock statement with this process and its named operation as shared advisory locks taken in the same round
    trip, which any other connection can read; unchanged outside a named write. The lock takes signed keys where
    pg_locks shows them unsigned."""
    names = NAMED.get()
    if names is None:
        return statement
    marks = [(PROCESS_MARK, os.getpid()), *((NAME_MARK, (code(name) ^ 1 << 31) - (1 << 31)) for name in names)]
    taken = ", ".join(f"pg_advisory_xact_lock_shared({kind}, {key})" for kind, key in marks)
    return f"SELECT {taken}, {statement.removeprefix('SELECT ')}"


@contextmanager
def naming(
    look: Callable[[int], Generator[Rows]], backend: int, into: list[dict[str, Any]], waited: float = 0.0
) -> Generator[None]:
    """Name into ``into`` who holds what ``backend`` waits for inside, once this wait and the ``waited`` seconds before
    it are NAME_AFTER_S old. The thread that looks is never waited for and adds nothing once the wait is over."""
    ended = threading.Event()
    with suppress(Exception):
        threading.Thread(
            target=_name, args=(look, backend, into, ended, waited), name="ledger-holder-look", daemon=True
        ).start()
    try:
        yield
    finally:
        ended.set()


def _name(
    look: Callable[[int], Generator[Rows]],
    backend: int,
    into: list[dict[str, Any]],
    ended: threading.Event,
    waited: float,
) -> None:
    since = time.perf_counter()
    if ended.wait(max(0.0, NAME_AFTER_S - waited)):
        return
    if not NAMING.acquire(blocking=False):
        into.append({"where": "database", "failed": "another look runs"})
        return
    seen: dict[tuple[Any, ...], dict[str, Any]] = {}
    try:
        names = {code(name): name for name in (*WRITES, *kinds_known())}
        with closing(look(backend)) as answers:
            for rows in answers:
                if ended.is_set():
                    return
                _noted(rows, names, round((time.perf_counter() - since) * 1000), seen, into)
                if ended.wait(NAME_EVERY_S):
                    return
    except Exception as error:
        if not ended.is_set():
            into.append({"where": "database", "failed": type(error).__name__})
    finally:
        NAMING.release()


def _noted(
    rows: Rows,
    names: dict[int, str],
    at: int,
    seen: dict[tuple[Any, ...], dict[str, Any]],
    into: list[dict[str, Any]],
) -> None:
    for backend, started, program, process, marks in rows:
        found = seen.get((backend, started))
        if found is None:
            found_names = sorted(
                (names.get(mark, "unknown") for mark in marks or ()), key=lambda n: (n not in WRITES, n)
            )
            operation = " ".join(found_names) or "unknown"
            found = {
                "where": "database",
                "process": process,
                "program": program,
                "operation": operation,
                "from_ms": at,
                "to_ms": at,
            }
            seen[backend, started] = found
            into.append(found)
        found["to_ms"] = at
