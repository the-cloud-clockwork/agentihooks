"""Which writes hold the one turn the lab queue's writes take, and for how long, printed as one line a minute.

A lease call only knows how long it waited for the turn. The line also times one hand over between threads and one store
read, since a write that holds the turn does little more than wait for those two.
"""

import sys
import time
from collections.abc import Callable, Generator
from contextlib import AbstractContextManager, contextmanager
from threading import Event, Thread

from scripts.ci_lab import lease_times, pass_times, stored_kinds
from scripts.inbox import store_calls

__all__ = ["EVERY_S", "LINE", "Holds", "clock"]

EVERY_S = 60.0
LINE = "turn line"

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


def _waited(asked: store_calls.Count) -> str:
    """What the writes waited for while they held the turn, the longest part first; nothing when they asked nothing."""
    if not asked.calls:
        return ""
    longest = sorted(((took, calls, name) for name, (took, calls) in asked.parts.items()), reverse=True)
    parts = "".join(f", {took:.1f} s for {calls} of {name}" for took, calls, name in longest)
    return f"it waited {asked.seconds:.1f} s for all {asked.calls} requests{parts}; "


def _stored() -> str:
    """The messages all steps of this process stored since the last line, those outside the turn included."""
    kinds, steps, batches = stored_kinds.STORED.take()
    if not steps:
        return ""
    named = ", ".join(f"{count} {kind}" for kind, count in kinds.most_common())
    return f"all steps stored {kinds.total()} messages in {steps} steps, {batches} of them batches: {named}; "


class Holds:
    """The seconds each kind of write held a turn, and what the writes waited for meanwhile. Given a store read, they
    are printed once `EVERY_S` passed, on a thread of their own, so neither a slow store nor a failed read reaches the
    write that ended the time."""

    def __init__(self, read: Callable[[], object] | None = None) -> None:
        self._read = read
        self._held: dict[str, list[float]] = {}
        self._asked = store_calls.Count()
        self._since = clock()

    @contextmanager
    def taken(self, turn: AbstractContextManager[object], name: str) -> Generator[None]:
        """Hold the turn for a write of this name."""
        ended: tuple[float, dict[str, list[float]], store_calls.Count] | None = None
        try:
            with lease_times.taken(turn):
                began, asked = clock(), store_calls.Count(store_calls.CURRENT.get())
                try:
                    with store_calls.into(asked):
                        yield
                finally:
                    ended = self._count(name, began, asked)
        finally:
            if ended is not None and self._read is not None:
                Thread(target=self._print, args=(*ended, self._read), name=LINE, daemon=True).start()

    def _count(
        self, name: str, began: float, asked: store_calls.Count
    ) -> tuple[float, dict[str, list[float]], store_calls.Count] | None:
        """Count one hold; the seconds, holds and requests since the last line when the next one is due."""
        now = clock()
        self._held.setdefault(name, []).append(now - began)
        self._asked.join(asked)
        if (passed := now - self._since) < EVERY_S:
            return None
        held, self._held, self._since = self._held, {}, now
        requests, self._asked = self._asked, store_calls.Count()
        return passed, held, requests

    def _print(
        self,
        passed: float,
        held: dict[str, list[float]],
        asked: store_calls.Count,
        read: Callable[[], object],
    ) -> None:
        whole = sum(map(sum, held.values()))
        print(
            f"turn of the queue held {whole:.1f} of {passed:.1f} s: {pass_times.named(held)}; {_waited(asked)}"
            f"{_stored()}a hand over between threads took {_timed(_hand_over)}, a store read {_timed(read)}",
            file=sys.stderr,
            flush=True,
        )
