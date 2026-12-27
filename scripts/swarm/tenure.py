"""What one step run may still do: the host locks it holds, the writes it has on their way, and whether it was given up.

A run given up while it holds a host lock, or that gets one later, stores nothing more. Its locks are free once the
last write that was on its way has ended, so whoever takes them next never works beside such a write."""

import sys
from collections.abc import Callable, Generator
from contextlib import contextmanager
from contextvars import ContextVar
from threading import Lock

from scripts.swarm.tick_stop import Stopped

REFUSED = "the pass gave this step up and let go of its host lock"


class GivenUp(Stopped):
    """Ends a run that was given up. It is no error of the step: timing records it as stopped, and no health check
    counts it."""


class Tenure:
    def __init__(self) -> None:
        self._guard = Lock()
        self._held: list[Callable[[], None]] = []
        self._on_way: set[object] = set()
        self._over = self._lost = False

    def take(self, free: Callable[[], None]) -> None:
        """Note a host lock the run just got; a run given up before that frees it at once and ends."""
        with self._guard:
            if not self._over:
                self._held.append(free)
                return
            self._lost = True
        free()
        raise GivenUp(REFUSED)

    def left(self, free: Callable[[], None]) -> None:
        """Free a lock the run is done with, unless that happened when it was given up; one of a run given up stays
        taken until the last write on its way ends."""
        with self._guard:
            if free not in self._held or (self._over and self._on_way):
                return
            self._held.remove(free)
        free()

    def give_up(self) -> None:
        with self._guard:
            self._over = True
            self._lost = self._lost or bool(self._held)
            freed = self._freed()
        _call(freed)

    def _freed(self) -> list[Callable[[], None]]:
        """The locks to free now, asked under the guard."""
        if not self._over or self._on_way:
            return []
        freed, self._held = self._held, []
        return freed

    @contextmanager
    def writing(self, gives_back: bool) -> Generator[None, None, None]:
        one = object()
        with self._guard:
            if self._lost and not (gives_back or INSIDE.get() in self._on_way or _ending()):
                raise GivenUp(REFUSED)
            self._on_way.add(one)
        token = INSIDE.set(one)
        try:
            yield
        finally:
            INSIDE.reset(token)
            with self._guard:
                self._on_way.remove(one)
                freed = self._freed()
            _call(freed)


CURRENT: ContextVar[Tenure | None] = ContextVar("tenure", default=None)
INSIDE: ContextVar[object] = ContextVar("tenure_write", default=None)


def _call(freed: list[Callable[[], None]]) -> None:
    for free in freed:
        free()


def _ending() -> bool:
    """Whether the run is on its way out after a refusal, where what it writes gives back what it had taken."""
    return isinstance(sys.exception(), GivenUp)


@contextmanager
def write(gives_back: bool = False) -> Generator[None, None, None]:
    """Hold one write of the current run, whatever writes it makes inside included, or raise GivenUp when the run may
    store nothing more. One that gives_back what the run had taken always goes through. Outside a step it does nothing."""
    if (tenure := CURRENT.get()) is None:
        yield
        return
    with tenure.writing(gives_back):
        yield


@contextmanager
def into(tenure: Tenure | None) -> Generator[None, None, None]:
    token = CURRENT.set(tenure)
    try:
        yield
    finally:
        CURRENT.reset(token)
