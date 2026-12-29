import signal
import sys
import threading
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from types import FrameType

from scripts.swarm.store import SwarmError

STEP_SECONDS = 120.0
TOTAL_SECONDS = 300.0


class _Deadline(BaseException):
    pass


class CloseSteps:
    def __init__(self) -> None:
        self.started = time.monotonic()
        self.ends = self.started + TOTAL_SECONDS
        self.name = "start close"
        self.limit = TOTAL_SECONDS

    def expired(self, signum: int, frame: FrameType | None) -> None:
        raise _Deadline(self.name)

    def call[T, **P](self, name: str, operation: Callable[P, T], *args: P.args, **kwargs: P.kwargs) -> T:
        self.name = name
        self.limit = min(STEP_SECONDS, self.ends - time.monotonic())
        if self.limit <= 0:
            raise _Deadline(name)
        signal.setitimer(signal.ITIMER_REAL, self.limit)
        print(f"close: {name} (limit {self.limit:g}s; total limit {TOTAL_SECONDS:g}s)", file=sys.stderr, flush=True)
        result = operation(*args, **kwargs)
        remaining = self.ends - time.monotonic()
        if remaining <= 0:
            raise _Deadline(name)
        signal.setitimer(signal.ITIMER_REAL, remaining)
        return result


@contextmanager
def bounded() -> Generator[CloseSteps]:
    if not hasattr(signal, "setitimer") or threading.current_thread() is not threading.main_thread():
        raise SwarmError("close deadlines require a POSIX main thread; retry swarm done from its command line")
    steps = CloseSteps()
    previous = signal.getsignal(signal.SIGALRM)
    timer = signal.getitimer(signal.ITIMER_REAL)
    signal.signal(signal.SIGALRM, steps.expired)
    try:
        signal.setitimer(signal.ITIMER_REAL, TOTAL_SECONDS)
        try:
            yield steps
        except _Deadline as exc:
            outcome = ""
            if steps.name == "save task":
                outcome = " The write outcome is unknown; the saved operation is kept for reconciliation."
            raise SwarmError(
                f"close: {steps.name} timed out within {steps.limit:g}s (total limit {TOTAL_SECONDS:g}s)."
                f"{outcome} No unanswered proof counts as passed. Check that step's service and retry the same "
                "swarm done command; every proof is checked again."
            ) from exc
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)
        delay, interval = timer
        if delay:
            delay = max(0.000001, delay - (time.monotonic() - steps.started))
        signal.setitimer(signal.ITIMER_REAL, delay, interval)
