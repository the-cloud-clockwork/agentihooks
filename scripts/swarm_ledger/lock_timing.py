import json
import logging
import os
import threading
import time
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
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


CURRENT: ContextVar[Hold | None] = ContextVar("ledger_lock_hold", default=None)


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


def operation(name: str) -> None:
    hold = CURRENT.get()
    if hold is not None:
        hold.operation = name


def phase(hold: Hold | None, name: str, wall: float, cpu: float) -> None:
    if hold is not None:
        values = hold.phases.setdefault(name, {"wall_ms": 0.0, "cpu_ms": 0.0})
        values["wall_ms"] += wall * 1000
        values["cpu_ms"] += cpu * 1000


def emit(record: dict[str, Any]) -> None:
    logging.getLogger(__name__).warning("ledger-lock %s", json.dumps(record, separators=(",", ":")))


def finish(hold: Hold | None, outcome: str) -> None:
    if hold is None or hold.finished:
        return
    hold.finished = True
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
                "outcome": outcome,
                "wall_ms": wall * 1000,
                "cpu_ms": cpu * 1000,
                "scheduler_wait_ms": queued * 1000 if queued is not None else None,
                "other_wait_ms": max(0.0, wall - cpu - queued) * 1000 if queued is not None else None,
                "phases": hold.phases,
            }
        )
    except Exception:
        pass
