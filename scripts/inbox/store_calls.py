"""Counts the record store requests made in a context, those of the threads that run in a copy of it included."""

import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
from threading import Lock, get_ident


class Count:
    """The requests made and the seconds waited on them since it was opened; each also counts in the one around it.
    in_row and in_row_s are those of the thread that opened it, where each request waits for the one before. parts holds
    the seconds and the number of the waits inside a request that have a name of their own."""

    def __init__(self, around: "Count | None" = None) -> None:
        self.calls, self.seconds = 0, 0.0
        self.in_row, self.in_row_s = 0, 0.0
        self.parts: dict[str, tuple[float, int]] = {}
        self._around, self._lock, self._thread = around, Lock(), get_ident()

    def add(self, seconds: float) -> None:
        with self._lock:
            self.calls += 1
            self.seconds += seconds
            if get_ident() == self._thread:
                self.in_row += 1
                self.in_row_s += seconds
        if self._around is not None:
            self._around.add(seconds)

    def named(self, part: str, seconds: float) -> None:
        with self._lock:
            waited, calls = self.parts.get(part, (0.0, 0))
            self.parts[part] = waited + seconds, calls + 1
        if self._around is not None:
            self._around.named(part, seconds)

    def join(self, other: "Count") -> None:
        """Add what another count holds; the one around this counts none of it."""
        with self._lock:
            self.calls += other.calls
            self.seconds += other.seconds
            for part, (seconds, calls) in other.parts.items():
                waited, before = self.parts.get(part, (0.0, 0))
                self.parts[part] = waited + seconds, before + calls


CURRENT: ContextVar[Count | None] = ContextVar("store_calls", default=None)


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
    since = time.perf_counter()
    try:
        yield
    finally:
        if (count := CURRENT.get()) is not None:
            count.add(time.perf_counter() - since)


@contextmanager
def part(name: str) -> Generator[None, None, None]:
    """Count a wait inside a request under its name; the request counts it in its own seconds too."""
    since = time.perf_counter()
    try:
        yield
    finally:
        if (count := CURRENT.get()) is not None:
            count.named(name, time.perf_counter() - since)
