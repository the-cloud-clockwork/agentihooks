"""The one turn the writes of the lab queue take, and a line a minute that names which writes held it and for how long.

A lease call only knows how long it waited for the turn. The line also times one hand over between threads and one store
read, since a write that holds the turn does little more than wait for those two.
"""

import sys
import time
from collections.abc import Callable, Generator
from contextlib import AbstractContextManager, contextmanager
from threading import Event, Lock, Thread

from scripts.ci_lab import lease_times, pass_times

__all__ = ["EVERY_S", "Turn", "clock"]

EVERY_S = 60.0

clock: Callable[[], float] = time.monotonic


def _hand_over() -> None:
    answered = Event()
    Thread(target=answered.set, daemon=True).start()
    answered.wait()


def _timed(call: Callable[[], object]) -> str:
    from scripts.storage.errors import StoreError

    began = clock()
    try:
        call()
    except StoreError as error:
        return type(error).__name__
    return f"{(clock() - began) * 1000:.0f} ms"


class Turn:
    """A lock that counts the seconds each kind of write holds it. Given a store read, it prints them every `EVERY_S`
    on the thread that then gives the turn back, once it is free again."""

    def __init__(
        self, lock: AbstractContextManager[object] | None = None, read: Callable[[], object] | None = None
    ) -> None:
        self._lock = Lock() if lock is None else lock
        self._read = read
        self._held: dict[str, list[float]] = {}
        self._since = clock()

    @contextmanager
    def taken(self, name: str) -> Generator[None]:
        """Hold the turn for a write of this name."""
        ended: tuple[float, dict[str, list[float]]] | None = None
        try:
            with lease_times.taken(self._lock):
                began = clock()
                try:
                    yield
                finally:
                    ended = self._count(name, began)
        finally:
            if ended is not None and self._read is not None:
                self._print(*ended, self._read)

    def _count(self, name: str, began: float) -> tuple[float, dict[str, list[float]]] | None:
        """Count one hold; the seconds and holds since the last line when the next one is due."""
        now = clock()
        self._held.setdefault(name, []).append(now - began)
        if (passed := now - self._since) < EVERY_S:
            return None
        held, self._held, self._since = self._held, {}, now
        return passed, held

    def _print(self, passed: float, held: dict[str, list[float]], read: Callable[[], object]) -> None:
        whole = sum(map(sum, held.values()))
        print(
            f"turn of the queue held {whole:.1f} of {passed:.1f} s: {pass_times.named(held)}; "
            f"a hand over between threads took {_timed(_hand_over)}, a store read {_timed(read)}",
            file=sys.stderr,
            flush=True,
        )
