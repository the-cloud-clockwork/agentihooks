"""What storing one grade of a CI lab scheduler pass took and how large it was, printed as one line once it is stored.

The line of a slow pass names only the seconds of all grades it kept, so one write of 21 seconds showed no reason.
"""

import sys
import time
from collections.abc import Generator, Mapping, Sized
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field

from scripts.ci_lab import pass_times
from scripts.inbox import store_calls

__all__ = ["Keep", "lap", "reported", "sized", "tried"]

ASKS = ("read", "write")
AFTER = {"": "document", "document": "read", "read": "fields", "fields": "write", "write": "read"}


@dataclass
class Lap:
    """The seconds of one part of a keep, over all its tries, with its store calls and the wait for them."""

    seconds: float = 0.0
    calls: int = 0
    waited_s: float = 0.0

    def text(self, name: str) -> str:
        asked = f" ({self.calls} calls, {self.waited_s:.2f} s waited)" if name in ASKS else ""
        return f"{name} {self.seconds:.2f} s{asked}"


@dataclass
class Keep:
    """One grade the pass stores: the parts it took, what the store held of it and what the last try changed."""

    run: str
    units: int
    asked: store_calls.Count
    laps: dict[str, Lap] = field(default_factory=dict[str, Lap])
    sizes: str = "nothing staged"
    tries: int = 0
    ended: str = ""
    began: float = field(default_factory=lambda: pass_times.clock())

    def __post_init__(self) -> None:
        self._last, self._calls, self._waited_s = self.began, 0, 0.0
        self.part = ""

    def lap(self, name: str) -> None:
        now, found = pass_times.clock(), self.laps.setdefault(name, Lap())
        found.seconds += now - self._last
        found.calls += self.asked.calls - self._calls
        found.waited_s += self.asked.seconds - self._waited_s
        self._last, self._calls, self._waited_s = now, self.asked.calls, self.asked.seconds
        self.part = name

    def line(self, processor_s: float) -> str:
        parts = ", ".join(lap.text(name) for name, lap in self.laps.items())
        return (
            f"keep of {self.run!r} took {pass_times.clock() - self.began:.2f} s, {processor_s:.2f} s on the processor: "
            f"{parts}; {self.units} units, {self.sizes}, tries {self.tries}{self.ended}"
        )


_keep: ContextVar[Keep | None] = ContextVar("keep", default=None)


def lap(name: str) -> None:
    """End a part of the keep this thread runs; outside one nothing is counted."""
    if (keep := _keep.get()) is not None:
        keep.lap(name)


def tried() -> None:
    """Begin a try of the keep this thread runs; the time since a staged one was the write another writer refused."""
    if (keep := _keep.get()) is not None and keep.part == "fields":
        keep.lap("write")


def sized(held: Mapping[str, str], changed: Mapping[str, str], gone: Sized) -> None:
    """Name what one try of the keep this thread runs found stored and what it changes."""
    if (keep := _keep.get()) is not None:
        keep.tries += 1
        keep.sizes = (
            f"held {len(held)} fields of {sum(map(len, held.values()))} bytes, "
            f"changed {len(changed)} of {sum(map(len, changed.values()))} bytes, removed {len(gone)}"
        )


@contextmanager
def reported(run: str, units: int) -> Generator[None]:
    """Print the line of the grade stored inside, one the store refused too."""
    keep = Keep(run, units, store_calls.Count(store_calls.CURRENT.get()))
    token, used = _keep.set(keep), time.thread_time()
    try:
        with store_calls.into(keep.asked):
            yield
    except Exception as error:
        keep.ended = f", ended on {type(error).__name__}"
        raise
    finally:
        _keep.reset(token)
        keep.lap(AFTER[keep.part])
        print(keep.line(time.thread_time() - used), file=sys.stderr, flush=True)
