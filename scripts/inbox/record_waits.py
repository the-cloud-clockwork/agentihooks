import json
import logging
import os
import time
from _thread import LockType
from collections.abc import Callable, Generator
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime
from threading import Lock, get_native_id
from typing import Any

CLAIM: ContextVar[tuple[int, int] | None] = ContextVar("claim_record_requests", default=None)
TOTALS: ContextVar[dict[str, tuple[float, int]] | None] = ContextVar("claim_record_totals", default=None)


@dataclass
class Request:
    operation: str
    claim: tuple[int, int]
    began: float = field(default_factory=lambda: time.perf_counter())
    requested_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())
    process_id: int = field(default_factory=os.getpid)
    native_thread_id: int = field(default_factory=get_native_id)
    started: float | None = None
    ended: float | None = None
    waits: dict[str, tuple[float, int]] = field(default_factory=dict)
    outcome: str = "returned"
    gate: LockType = field(default_factory=Lock, repr=False)

    async def measured(self, call: Any) -> Any:
        with self.gate:
            self.started = time.perf_counter()
        token = CURRENT.set(self)
        try:
            return await call
        finally:
            self.ended = time.perf_counter()
            CURRENT.reset(token)

    def finish(self) -> None:
        with suppress(Exception):
            finished = time.perf_counter()
            wall = finished - self.began
            ended, started = self.ended, self.started
            ended = ended if ended is not None and ended <= finished else None
            started = started if started is not None and started <= finished else None
            elapsed = {
                "wall": wall,
                "queue": started - self.began if started is not None else None,
                "coroutine": ended - started if started is not None and ended is not None else None,
                "resume": finished - ended if ended is not None else None,
            }
            if self.claim == (self.process_id, self.native_thread_id) and (totals := TOTALS.get()) is not None:
                for name, seconds in elapsed.items():
                    if seconds is not None:
                        before, calls = totals.get(name, (0.0, 0))
                        totals[name] = before + seconds, calls + 1
                for name, (seconds, calls) in self.waits.copy().items():
                    before, samples = totals.get(name, (0.0, 0))
                    totals[name] = before + seconds, samples + calls
            if wall <= 1:
                return
            report = {
                "operation": self.operation,
                "requested_at": self.requested_at,
                "finished_at": datetime.now(UTC).isoformat(),
                "claim_process_id": self.claim[0],
                "claim_native_thread_id": self.claim[1],
                "process_id": self.process_id,
                "native_thread_id": self.native_thread_id,
                "wall_ms": wall * 1000,
                "queue_ms": elapsed["queue"] * 1000 if elapsed["queue"] is not None else None,
                "coroutine_ms": elapsed["coroutine"] * 1000 if elapsed["coroutine"] is not None else None,
                "resume_ms": elapsed["resume"] * 1000 if elapsed["resume"] is not None else None,
                "waits": {
                    name: {"wall_ms": seconds * 1000, "calls": calls}
                    for name, (seconds, calls) in self.waits.copy().items()
                },
                "outcome": self.outcome,
            }
            logging.getLogger(__name__).warning("claim-record-request %s", json.dumps(report, separators=(",", ":")))


CURRENT: ContextVar[Request | None] = ContextVar("claim_record_request_waits", default=None)


@contextmanager
def claiming() -> Generator[None, None, None]:
    token = CLAIM.set((os.getpid(), get_native_id()))
    totals = TOTALS.set({})
    try:
        yield
    finally:
        TOTALS.reset(totals)
        CLAIM.reset(token)


def run(call: Any, runner: Callable[[Any], Any]) -> Any:
    claim = CLAIM.get()
    if claim is None:
        return runner(call)
    request = Request(str(getattr(call, "__qualname__", type(call).__name__)), claim)
    measured = request.measured(call)
    measured.__name__ = getattr(call, "__name__", measured.__name__)
    measured.__qualname__ = request.operation
    try:
        return runner(measured)
    except BaseException as error:
        request.outcome = type(error).__name__
        raise
    finally:
        with request.gate:
            if request.started is None:
                call.close()
        request.finish()


@contextmanager
def part(name: str) -> Generator[None, None, None]:
    if CURRENT.get() is None:
        yield
    else:
        since = time.perf_counter()
        try:
            yield
        finally:
            waited(name, time.perf_counter() - since)


def waited(name: str, seconds: float) -> None:
    if (request := CURRENT.get()) is not None:
        before, calls = request.waits.get(name, (0.0, 0))
        request.waits[name] = before + seconds, calls + 1
