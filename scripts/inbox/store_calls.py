"""Counts the record store requests made in a context, those of the threads that run in a copy of it included."""

import inspect
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
from threading import Lock, get_ident

from scripts.inbox import record_waits


class Count:
    """The requests made and the seconds waited on them since it was opened; each also counts in the one around it.
    in_row and in_row_s are those of the thread that opened it, where each request waits for the one before. parts holds
    the seconds and the number of the waits inside a request that have a name of their own."""

    def __init__(self, around: "Count | None" = None, *, trace: bool = False) -> None:
        self.calls, self.seconds = 0, 0.0
        self.in_row, self.in_row_s = 0, 0.0
        self.parts: dict[str, tuple[float, int]] = {}
        self.trace = trace or (around is not None and around.trace)
        self.functions: dict[str, tuple[float, int]] = {}
        self.slowest: tuple[str, float] = ("", 0.0)
        self._around, self._lock, self._thread = around, Lock(), get_ident()

    def add(self, seconds: float, function: str = "") -> None:
        with self._lock:
            self.calls += 1
            self.seconds += seconds
            if get_ident() == self._thread:
                self.in_row += 1
                self.in_row_s += seconds
            if self.trace and function:
                waited, calls = self.functions.get(function, (0.0, 0))
                self.functions[function] = waited + seconds, calls + 1
                if seconds > self.slowest[1]:
                    self.slowest = function, seconds
        if self._around is not None:
            self._around.add(seconds, function)

    def named(self, part: str, seconds: float, calls: int = 1) -> None:
        with self._lock:
            waited, before = self.parts.get(part, (0.0, 0))
            self.parts[part] = waited + seconds, before + calls
        if self._around is not None:
            self._around.named(part, seconds, calls)

    def join(self, other: "Count") -> None:
        with self._lock:
            self.calls += other.calls
            self.seconds += other.seconds
            if self.trace:
                for function, (seconds, calls) in other.functions.items():
                    waited, before = self.functions.get(function, (0.0, 0))
                    self.functions[function] = waited + seconds, before + calls
                if other.slowest[1] > self.slowest[1]:
                    self.slowest = other.slowest
        for part, (seconds, calls) in other.parts.items():
            self.named(part, seconds, calls)


CURRENT: ContextVar[Count | None] = ContextVar("store_calls", default=None)


def _caller() -> str:
    frame = inspect.currentframe()
    skipped = {
        __name__,
        "contextlib",
        "scripts.inbox.records",
        "scripts.inbox.record_store",
        "scripts.inbox.record_client",
    }
    try:
        while frame is not None:
            module = str(frame.f_globals.get("__name__", ""))
            if module not in skipped:
                return f"{module}.{frame.f_code.co_qualname}"
            frame = frame.f_back
        return "unknown"
    finally:
        del frame


@contextmanager
def into(count: Count) -> Generator[None, None, None]:
    token = CURRENT.set(count)
    try:
        yield
    finally:
        CURRENT.reset(token)


def counted[**P, T](run: Callable[P, T]) -> Callable[P, T]:
    """run with a count of its own open, inside the one open around it."""

    @wraps(run)
    def counting(*args: P.args, **kwargs: P.kwargs) -> T:
        with into(Count(CURRENT.get())):
            return run(*args, **kwargs)

    return counting


@contextmanager
def request() -> Generator[None, None, None]:
    count = CURRENT.get()
    function = _caller() if count is not None and count.trace else ""
    since = time.perf_counter()
    try:
        yield
    finally:
        if (count := CURRENT.get()) is not None:
            count.add(time.perf_counter() - since, function)


@contextmanager
def part(name: str) -> Generator[None, None, None]:
    """Count a wait inside a request under its name; the request counts it in its own seconds too."""
    since = time.perf_counter()
    try:
        yield
    finally:
        seconds = time.perf_counter() - since
        if (count := CURRENT.get()) is not None:
            count.named(name, seconds)
        record_waits.waited(name, seconds)
