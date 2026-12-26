"""The seconds each step of a CI lab scheduler pass takes, printed at the end of a slow pass.

The scheduler prints what a pass did only once it ended, so its log could not say which step held a pass of 200 seconds.
A step's seconds include those of the steps it calls. Only the thread of the pass is counted: a context variable holds
the counts, and a thread started beside the pass has none.
"""

import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps

__all__ = ["SLOW_S", "clock", "reported", "step"]

SLOW_S = 10.0
NAMED_S = 0.1

clock: Callable[[], float] = time.monotonic
_steps: ContextVar[dict[str, list[float]] | None] = ContextVar("steps", default=None)


def step[**P, T](name: str) -> Callable[[Callable[P, T]], Callable[P, T]]:
    """Count each call of a function under the name in the pass that runs on its thread, a call that raises too."""

    def timed(function: Callable[P, T]) -> Callable[P, T]:
        @wraps(function)
        def call(*args: P.args, **kwargs: P.kwargs) -> T:
            steps = _steps.get()
            if steps is None:
                return function(*args, **kwargs)
            began = clock()
            try:
                return function(*args, **kwargs)
            finally:
                steps.setdefault(name, []).append(clock() - began)

        return call

    return timed


@contextmanager
def reported() -> Generator[None]:
    """Count the steps called inside and print them, the longest first, when the whole took `SLOW_S` or more."""
    steps: dict[str, list[float]] = {}
    token, began = _steps.set(steps), clock()
    try:
        yield
    finally:
        _steps.reset(token)
        if (whole := clock() - began) >= SLOW_S:
            longest = sorted(((sum(took), len(took), name) for name, took in steps.items()), key=lambda row: -row[0])
            named = [f"{name} {took:.1f} s in {calls}" for took, calls, name in longest if took >= NAMED_S]
            print(f"pass took {whole:.1f} s: {', '.join(named) or 'no step named'}", flush=True)
