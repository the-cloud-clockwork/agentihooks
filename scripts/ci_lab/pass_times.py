"""The seconds each step of a CI lab scheduler pass or mutation preparation takes, printed at the end of a slow one.

The scheduler prints what a pass did only once it ended, so its log could not say which step held a pass of 200 seconds.
A step's seconds include those of the steps it calls. Only the thread of the pass is counted: a context variable holds
the counts, and a thread started beside the pass has none. A child process counts its own steps and hands them back.
"""

import time
from collections.abc import Callable, Generator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps

__all__ = ["SLOW_S", "add", "clock", "counted", "named", "part", "reported", "step"]

SLOW_S = 10.0
NAMED_S = 0.1

clock: Callable[[], float] = time.monotonic


class _Counts(dict[str, list[float]]):
    """The seconds of each call by step, and of the outermost steps alone, which overlap no other."""

    def __init__(self) -> None:
        super().__init__()
        self.running = 0
        self.outermost = 0.0


_steps: ContextVar[_Counts | None] = ContextVar("steps", default=None)


@contextmanager
def part(name: str) -> Generator[None]:
    """Count the block under the name in the pass that runs on its thread, a block that raises too."""
    steps = _steps.get()
    if steps is None:
        yield
        return
    steps.running += 1
    began = clock()
    try:
        yield
    finally:
        took = clock() - began
        steps.running -= 1
        steps.setdefault(name, []).append(took)
        if not steps.running:
            steps.outermost += took


def step[**P, T](name: str) -> Callable[[Callable[P, T]], Callable[P, T]]:
    """Count each call of a function under the name in the pass that runs on its thread, a call that raises too."""

    def timed(function: Callable[P, T]) -> Callable[P, T]:
        @wraps(function)
        def call(*args: P.args, **kwargs: P.kwargs) -> T:
            with part(name):
                return function(*args, **kwargs)

        return call

    return timed


def add(counts: Mapping[str, Sequence[float]]) -> None:
    """Count the steps another process counted in the pass that runs on this thread."""
    steps = _steps.get()
    if steps is not None:
        for name, took in counts.items():
            steps.setdefault(name, []).extend(took)


@contextmanager
def counted() -> Generator[_Counts]:
    """Yield the seconds of each call of each step inside by its name, filled as they end."""
    steps = _Counts()
    token = _steps.set(steps)
    try:
        yield steps
    finally:
        _steps.reset(token)


def named(steps: Mapping[str, Sequence[float]]) -> str:
    """The steps of `NAMED_S` or more with their seconds and calls, the longest first."""
    longest = sorted(((sum(took), len(took), name) for name, took in steps.items()), key=lambda row: -row[0])
    rows = [f"{name} {took:.1f} s in {calls}" for took, calls, name in longest if took >= NAMED_S]
    return ", ".join(rows) or "no step named"


@contextmanager
def reported(work: str = "pass") -> Generator[None]:
    """Count the steps called inside and print them after the name of the work, the longest first, then the seconds no
    step holds, when the whole took `SLOW_S` or more."""
    began = clock()
    with counted() as steps:
        try:
            yield
        finally:
            if (whole := clock() - began) >= SLOW_S:
                rest = whole - steps.outermost
                unnamed = f"; {rest:.1f} s in no step" if rest >= NAMED_S else ""
                print(f"{work} took {whole:.1f} s: {named(steps)}{unnamed}", flush=True)
