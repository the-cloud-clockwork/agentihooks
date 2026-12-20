import asyncio
import json
import time
from concurrent.futures import Future
from concurrent.futures import wait as wait_for
from contextvars import copy_context
from threading import Event, Thread
from typing import TYPE_CHECKING

from scripts.events import scheduler_state
from scripts.events import state as event_state
from scripts.events.bus import StateConflict
from scripts.scheduler import service
from scripts.scheduler.core import PROCESS_OWNER, Scheduler

if TYPE_CHECKING:
    from scripts.events.bus import StateStore

CREATE_SECONDS = 5
COOLDOWN_SECONDS = 60
_retry_at = 0.0
RECHECK_S = 30
POLL_S = 0.2
DONE = ("fired", "cancelled", "stopped")


def wake(event: dict, delivery_id: str, state: "StateStore") -> None:
    from scripts.events.scheduler_state import wake as wake_legacy

    wake_legacy(state, json.loads(event["payload"])["key"], delivery_id)


def _recheck(deadline: float | None, now: float) -> float:
    if deadline is None:
        return RECHECK_S
    return min(RECHECK_S, max(0.0, deadline - now))


class Timer:
    def __init__(self, delay: float, *, state: "StateStore | None" = None) -> None:
        self.closed = False
        self.cancelled = Event()
        scheduler = Scheduler(state)
        self.entry = scheduler.timer(owner=PROCESS_OWNER, payload=json.dumps({"delay": delay}), delay=delay)
        try:
            self.entry.start()
        except KeyError as exc:
            if exc.args != (self.entry.id,):
                raise
            self.closed = True
            return
        try:
            service.ensure_running()
        except BaseException:
            self.close()
            raise

    def _rang(self) -> bool:
        try:
            return self.entry.state in DONE
        except KeyError:
            self.closed = True
            return True

    def wait(self, timeout: float | None = None) -> None:
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            now = time.monotonic()
            recheck = now + _recheck(deadline, now)
            while time.monotonic() < recheck:
                if self.cancelled.is_set() or self._rang():
                    return
                self.cancelled.wait(min(POLL_S, max(0.0, recheck - time.monotonic())))
            if deadline is not None and time.monotonic() >= deadline:
                return
            service.ensure_running()

    def close(self) -> None:
        if self.closed:
            return
        try:
            self.entry.scheduler.retire(self.entry.id)
        except KeyError as exc:
            if exc.args != (self.entry.id,):
                raise
        self.closed = True

    def __enter__(self) -> "Timer":
        return self

    def __exit__(self, *_args) -> None:
        self.close()


def _cooldown() -> None:
    global _retry_at
    _retry_at = time.monotonic() + COOLDOWN_SECONDS


def _scheduled(delay: float, state: "StateStore | None", timeout: float | None, started: float) -> bool:
    created: Future[bool] = Future()
    finished: Future[bool] = Future()
    end = started + (delay if timeout is None else timeout)
    create_by = min(started + CREATE_SECONDS, end)

    def run() -> None:
        try:
            event_state.WRITE_DEADLINE.set(create_by)
            with Timer(delay, state=state) as timer:
                try:
                    if time.monotonic() >= create_by:
                        raise TimeoutError("scheduler timer creation timed out")
                    event_state.WRITE_DEADLINE.set(end)
                    created.set_result(True)
                    if not timer.closed:
                        timer.wait(max(0.0, end - time.monotonic()))
                    finished.set_result(not timer.closed)
                finally:
                    event_state.WRITE_DEADLINE.set(time.monotonic() + CREATE_SECONDS)
        except (StateConflict, *event_state.unanswered({event_state.BACKEND_ENV: scheduler_state.backend()})):
            if not created.done():
                created.set_result(False)
                return
            _cooldown()
            if not finished.done():
                finished.set_result(False)
        except BaseException as exc:
            if finished.done():
                raise
            (finished if created.done() else created).set_exception(exc)

    Thread(target=copy_context().run, args=(run,), daemon=True).start()
    ready = wait_for((created,), timeout=max(0.0, create_by - time.monotonic()))
    if not ready.done or not created.result():
        _cooldown()
        return False
    if wait_for((finished,), timeout=max(0.0, end - time.monotonic())).done:
        return finished.result()
    return True


def wait(delay: float, state: "StateStore | None" = None, timeout: float | None = None) -> None:
    if delay < 0:
        raise ValueError("delay must not be negative")
    started = time.monotonic()
    duration = delay if timeout is None else min(delay, timeout)
    if duration <= 0:
        return
    if started >= _retry_at and _scheduled(delay, state, timeout, started):
        return
    Event().wait(max(0.0, started + duration - time.monotonic()))


async def async_wait(delay: float) -> None:
    with Timer(delay) as timer:
        waiting = asyncio.create_task(asyncio.to_thread(timer.wait))
        try:
            await asyncio.shield(waiting)
        finally:
            if not waiting.done():
                timer.cancelled.set()
                await waiting
