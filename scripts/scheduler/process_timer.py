"""Waits of long running processes: each sleeps in its own process and stores nothing.

A wait still keeps the machine's scheduler running, which fires the crons and timers other processes set.
"""

import asyncio
import time
from contextlib import suppress
from threading import Event

from scripts.scheduler import service

RECHECK_S = 30


def _keep_scheduler() -> None:
    """A scheduler that cannot start must not end the wait of the process that found it down."""
    with suppress(OSError):
        service.ensure_running()


def _end(delay: float) -> float:
    if delay < 0:
        raise ValueError("delay must not be negative")
    return time.monotonic() + delay


def _nap(end: float) -> float:
    return min(RECHECK_S, max(0.0, end - time.monotonic()))


def wait(delay: float, timeout: float | None = None) -> None:
    end = _end(delay)
    if timeout is not None:
        end = min(end, time.monotonic() + timeout)
    while time.monotonic() < end:
        _keep_scheduler()
        Event().wait(_nap(end))


async def async_wait(delay: float, *, start_scheduler: bool = True) -> None:
    """Sleeps before an optional scheduler check, which loads the swarm store."""
    end = _end(delay)
    while time.monotonic() < end:
        await asyncio.sleep(_nap(end))
        if start_scheduler:
            await asyncio.to_thread(_keep_scheduler)
