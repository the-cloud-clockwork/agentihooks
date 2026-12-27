"""What one lease call of a CI lab worker took and what its walk met, printed as one line once it is answered.

The access log names only the status of a call, so a free slot beside waiting units showed no reason.
"""

import sys
import time
from collections import Counter
from collections.abc import Generator
from contextlib import AbstractContextManager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field

from scripts.ci_lab import memory_trace, pass_times, requirements
from scripts.ci_lab.delivery import CLASSES
from scripts.ci_lab.units import Unit

__all__ = ["Call", "current", "reported", "taken", "waited"]

MIB = 1024**2


@dataclass
class Call:
    """One lease call: what the worker asked with, what the walks of the pending order met and what it was granted."""

    worker: str = ""
    free_slots: int = 0
    free_memory_bytes: int = 0
    wait_ms: int = 0
    granted: Counter[str] = field(default_factory=Counter[str])
    walks: int = 0
    past: int = 0
    left_out: Counter[str] = field(default_factory=Counter[str])
    ended: str = "no walk"
    turns: list[float] = field(default_factory=list[float])

    def grant(self, rank: int, unit: Unit, memory_bytes: int) -> None:
        """Count a granted unit by its class, its kind, the job of a static one and its charge."""
        job = f"/{requirements.job_of(unit.members)}" if unit.kind == "static" else ""
        tier = CLASSES[rank] if rank < len(CLASSES) else "unranked"
        self.granted[f"{tier} {unit.kind}{job} at {memory_bytes // MIB} MiB"] += 1

    def line(self, took_s: float, processor_s: float, steps: str) -> str:
        reasons = sorted(self.left_out.items(), key=lambda row: (-row[1], row[0]))
        left_out = ", ".join(f"{reason} {count}" for reason, count in reasons) or "none"
        granted = ", ".join(f"{count} {name}" for name, count in sorted(self.granted.items()))
        return (
            f"lease call of {self.worker!r} took {took_s:.1f} s, {processor_s:.2f} s on the processor: {steps}; "
            f"walks {self.walks}, past {self.past} units, left out {left_out}, ended on {self.ended}; "
            f"asked with {self.free_slots} slots, {self.free_memory_bytes // MIB} MiB and {self.wait_ms} ms to wait, "
            f"granted {self.granted.total()}" + (granted and f": {granted}")
        )


_call: ContextVar[Call | None] = ContextVar("call", default=None)


def current() -> Call:
    """The lease call this thread answers; outside one, a call nobody prints."""
    return _call.get() or Call()


@contextmanager
def reported(worker: str) -> Generator[Call]:
    """Count the steps called inside and print the line of the call, one that raises too."""
    call = Call(worker)
    token, began, used = _call.set(call), pass_times.clock(), time.thread_time()
    with pass_times.counted() as steps:
        try:
            yield call
        except Exception as error:
            call.ended = type(error).__name__
            raise
        finally:
            _call.reset(token)
            if call.turns:
                steps["turn"] = call.turns
            line = call.line(pass_times.clock() - began, time.thread_time() - used, pass_times.named(steps))
            print(line + memory_trace.line(steps.memory), file=sys.stderr, flush=True)


@contextmanager
def taken(turn: AbstractContextManager[object]) -> Generator[None]:
    """Hold the turn, its wait counted in the lease call of this thread. The pass counts no wait here."""
    call = _call.get()
    began = 0.0 if call is None else pass_times.clock()
    with turn:
        if call is not None:
            call.turns.append(pass_times.clock() - began)
        yield


@contextmanager
def waited() -> Generator[None]:
    """Count the time inside as a wait for the turn in the lease call of this thread."""
    call = _call.get()
    began = 0.0 if call is None else pass_times.clock()
    try:
        yield
    finally:
        if call is not None:
            call.turns.append(pass_times.clock() - began)
