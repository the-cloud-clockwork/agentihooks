import itertools
import json
import os
import sys
import threading
import time
from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Any

PREFIX = "ci-lab worker memory "
ACTIVE_LIMIT = 64
STARTED_NS = time.time_ns()
LOCK = threading.RLock()
SEQUENCE = itertools.count()
SPANS = itertools.count()


@dataclass(frozen=True)
class Work:
    worker: str
    job: str
    kind: str


CURRENT: ContextVar[Work | None] = ContextVar("lab_worker_memory", default=None)
ACTIVE: dict[int, tuple[Work, str]] = {}


def read() -> dict[str, int] | None:
    try:
        rows = [line.split() for line in Path("/proc/self/status").read_text().splitlines()]
        found = {row[0]: int(row[1]) * 1024 for row in rows if row and row[0] in ("VmRSS:", "VmHWM:")}
    except (OSError, ValueError, IndexError):
        return None
    if len(found) != 2 or any(value < 0 for value in found.values()):
        return None
    return {"rss_bytes": found["VmRSS:"], "high_water_bytes": found["VmHWM:"]}


def _identity(work: Work) -> dict[str, Any]:
    return {"worker": work.worker, "pid": os.getpid(), "trace_started_ns": STARTED_NS}


def _emit(work: Work, name: str, span: int, event: str) -> None:
    active = [
        {"span": key, "job": other.job, "kind": other.kind, "stage": stage}
        for key, (other, stage) in itertools.islice(ACTIVE.items(), ACTIVE_LIMIT)
    ]
    record = {
        "sequence": next(SEQUENCE),
        "time_ns": time.time_ns(),
        "process": _identity(work),
        "job": work.job,
        "kind": work.kind,
        "stage": name,
        "span": span,
        "event": event,
        "memory": read(),
        "active": active,
        "active_omitted": max(0, len(ACTIVE) - len(active)),
    }
    try:
        print(PREFIX + json.dumps(record, separators=(",", ":")), file=sys.stderr, flush=True)
    except (OSError, ValueError):
        return


@contextmanager
def stage(name: str) -> Generator[None]:
    work = CURRENT.get()
    if work is None:
        yield
        return
    with LOCK:
        span = next(SPANS)
        ACTIVE[span] = (work, name)
        _emit(work, name, span, "start")
    try:
        yield
    finally:
        with LOCK:
            ACTIVE.pop(span)
            _emit(work, name, span, "end")


@contextmanager
def unit(worker: str, job: str, kind: str) -> Generator[None]:
    token = CURRENT.set(Work(worker, job, kind))
    try:
        with stage("unit"):
            yield
    finally:
        CURRENT.reset(token)


def report() -> dict[str, Any]:
    work = CURRENT.get()
    if work is None:
        return {}
    memory = read() or {"rss_bytes": None, "high_water_bytes": None}
    return {"worker_process": {**_identity(work), **memory}}
