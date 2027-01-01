import inspect
import json
import logging
import os
import threading
import time
from collections import Counter
from collections.abc import Callable, Generator, Iterable
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from types import FrameType
from typing import Any


@dataclass(frozen=True)
class Stamp:
    wall: float
    cpu: float
    queued: float | None
    at: str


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


CURRENT: ContextVar[Hold | None] = ContextVar("ledger_lock_hold", default=None)
LOOK_AFTER_S = 2.0
LOOKING = threading.Lock()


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


def operation(name: str, kinds: Iterable[object] = ()) -> None:
    hold = CURRENT.get()
    if hold is None:
        return
    hold.operation = name
    try:
        from scripts.swarm_ledger import ledger_core

        known = {
            "add",
            "edit",
            "delete",
            "clear",
            *ledger_core.SYNC_KINDS,
            *ledger_core.EXTENSION_OPS,
            *ledger_core.AGENT_OPS,
            *ledger_core.ARTIFACT_OPS,
        }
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
        if wall <= 1:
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
                "backend": hold.backend,
            }
        )
    except Exception:
        pass
