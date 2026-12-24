"""Counts the record store requests made in a context, those of the threads that run in a copy of it included."""

import time
from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar
from threading import Lock


class Count:
    """The requests made and the seconds waited on them since it was opened; each also counts in the one around it."""

    def __init__(self, around: "Count | None" = None) -> None:
        self.calls, self.seconds = 0, 0.0
        self._around, self._lock = around, Lock()

    def add(self, seconds: float) -> None:
        with self._lock:
            self.calls += 1
            self.seconds += seconds
        if self._around is not None:
            self._around.add(seconds)


CURRENT: ContextVar[Count | None] = ContextVar("store_calls", default=None)


@contextmanager
def into(count: Count) -> Generator[None, None, None]:
    token = CURRENT.set(count)
    try:
        yield
    finally:
        CURRENT.reset(token)


@contextmanager
def request() -> Generator[None, None, None]:
    since = time.perf_counter()
    try:
        yield
    finally:
        if (count := CURRENT.get()) is not None:
            count.add(time.perf_counter() - since)
