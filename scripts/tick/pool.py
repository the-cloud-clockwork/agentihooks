"""Per pass tick executor: tick mode, two lane deadlines, the critical heartbeat, per agent fan out and call caps."""

import fcntl
from collections import deque
from collections.abc import Callable, Generator, Iterable, Mapping
from concurrent.futures import Future, ThreadPoolExecutor, wait
from contextlib import contextmanager
from contextvars import ContextVar, copy_context
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from threading import BoundedSemaphore, Event, Lock, Thread, Timer, local
from time import monotonic
from types import MappingProxyType
from typing import IO, ParamSpec, TypeVar

from scripts.tick.deadline import Deadline

__all__ = [
    "CLOSING_LANE",
    "CLOSING_S",
    "CRITICAL_S",
    "LIMITS",
    "PARALLEL",
    "RESERVES",
    "RESERVE_SHARES",
    "SEQUENTIAL",
    "SLOW_LANE",
    "SLOW_S",
    "WORKERS",
    "HostLock",
    "Pass",
    "Placer",
    "active",
    "fan_out",
    "limit",
    "reserved",
    "running",
]

PARALLEL = "parallel"
SEQUENTIAL = "sequential"
CRITICAL_S = 60.0
SLOW_S = 59.0
WORKERS = 8
SLOW_LANE = "slow"
CLOSING_LANE = "closing"
CLOSING_S = 30.0
LATER_GRACE_S = 1.0
LIMITS = {"herdr": 6, "github": 4}
RESERVE_SHARES: Mapping[str, float] = MappingProxyType({"spawn": 1 / 3})
SPAWN_RESERVE_S = CRITICAL_S * RESERVE_SHARES["spawn"]
RESERVES: Mapping[str, float] = MappingProxyType({"spawn": SPAWN_RESERVE_S})

_GATES = {name: BoundedSemaphore(cap) for name, cap in LIMITS.items()}


def _handoff(workers: int) -> ThreadPoolExecutor:
    """Return the workers of a pass's handed off steps, as many as the pass's step workers."""
    return ThreadPoolExecutor(max_workers=workers, thread_name_prefix="tick-handed")


Done = TypeVar("Done")
Call = ParamSpec("Call")
Queued = tuple[Callable[[], bool], Callable[[], None]]


def _settle(future: Future[Done], call: Callable[[], Done]) -> None:
    """Run ``call`` into ``future`` unless ``future`` was cancelled before it started."""
    if not future.set_running_or_notify_cancel():
        return
    try:
        result = call()
    except BaseException as error:
        future.set_exception(error)
    else:
        future.set_result(result)


class Placer(ThreadPoolExecutor):
    """The one worker of a pass's steps that take the host placement lock: a call queued with ``first`` starts before
    every call queued with ``submit``, each kind in the order it was queued."""

    def __init__(self) -> None:
        """Start one worker named for placing steps, with no call queued."""
        super().__init__(max_workers=1, thread_name_prefix="tick-placing")
        self._queued = Lock()
        self._ahead: deque[Queued] = deque()
        self._behind: deque[Queued] = deque()

    def submit(self, fn: Callable[Call, Done], /, *args: Call.args, **kwargs: Call.kwargs) -> Future[Done]:
        """Queue ``fn`` behind every call already queued and return its future."""
        return self._queue(self._behind, partial(fn, *args, **kwargs))

    def first(self, fn: Callable[Call, Done], /, *args: Call.args, **kwargs: Call.kwargs) -> Future[Done]:
        """Queue ``fn`` ahead of every call queued with ``submit``, behind those already queued with ``first``, and
        return its future."""
        return self._queue(self._ahead, partial(fn, *args, **kwargs))

    def _queue(self, line: deque[Queued], call: Callable[[], Done]) -> Future[Done]:
        """Queue ``call`` on ``line`` with one turn of the worker, refused once the worker shut down."""
        future: Future[Done] = Future()
        with self._queued:
            super().submit(self._next)
            line.append((future.cancel, partial(_settle, future, call)))
        return future

    def _next(self) -> None:
        """Run the call queued first ahead, else the one queued first behind, when one is left."""
        with self._queued:
            line = self._ahead or self._behind
            if not line:
                return
            _, run = line.popleft()
        run()

    def _drop(self) -> list[Callable[[], bool]]:
        """Remove every queued call and return the cancels of their futures."""
        cancels = [cancel for cancel, _ in (*self._ahead, *self._behind)]
        self._ahead.clear()
        self._behind.clear()
        return cancels

    def shutdown(self, wait: bool = True, *, cancel_futures: bool = False) -> None:
        """Take no more calls, cancel every queued call when ``cancel_futures`` and wait for the running one when
        ``wait``."""
        with self._queued:
            super().shutdown(wait=False, cancel_futures=cancel_futures)
            cancels = self._drop() if cancel_futures else []
        for cancel in cancels:
            cancel()
        if wait:
            super().shutdown(wait=True)


def _placer() -> Placer:
    """Return the one worker of a pass's steps that take the host placement lock."""
    return Placer()


Item = TypeVar("Item")
Found = TypeVar("Found")


@dataclass(frozen=True)
class Pass:
    """One tick pass: its mode, worker bound, the deadlines of its critical and slow lanes and the seconds at the end
    of a lane each reserved step holds back from the steps it needs."""

    mode: str
    workers: int
    critical: Deadline
    slow: Deadline
    slots: BoundedSemaphore
    steps: ThreadPoolExecutor
    fans: ThreadPoolExecutor
    closing_s: float = CLOSING_S
    reserves: Mapping[str, float] = RESERVES
    closer: list[Deadline] = field(default_factory=list[Deadline], compare=False)
    later: list[Thread] = field(default_factory=list[Thread], compare=False)
    handed: dict[str, Event] = field(default_factory=dict[str, Event], compare=False)
    gone: set[str] = field(default_factory=set[str], compare=False)
    guard: Lock = field(default_factory=Lock, compare=False)
    tracked: set[str] = field(default_factory=set[str], compare=False)
    handoff: ThreadPoolExecutor | None = field(default=None, compare=False)
    placer: Placer = field(default_factory=_placer, compare=False)
    slow_origin: float = 0.0
    slow_budgets: dict[str, float] | None = field(default=None, compare=False)
    later_done: list[Event] = field(default_factory=list[Event], compare=False)

    def executor(self, name: str, placing: bool) -> ThreadPoolExecutor:
        """Return the workers step ``name`` runs on: the pass's one placement worker when it is ``placing`` under the
        host placement lock, so a step waiting for that lock holds no other worker; else the handed off steps' own
        when the pass has them, else the pass's step workers, so the handed lane never takes a worker from the rest
        of the pass."""
        if placing:
            return self.placer
        return self.handoff if self.handoff is not None and self.handed_of((name,)) else self.steps

    def hand(self, names: Iterable[str]) -> None:
        """Mark each step in ``names`` handed off to run on after its group, pending until ``end`` marks it."""
        with self.guard:
            self.handed.update((name, Event()) for name in names)

    def track(self, names: Iterable[str]) -> None:
        """Mark each step in ``names``, run by its own group, awaited by that group's handed off steps until ``end``
        marks it; a tracked step is neither handed off nor pending."""
        with self.guard:
            fresh = [name for name in names if name not in self.handed]
            self.handed.update((name, Event()) for name in fresh)
            self.tracked.update(fresh)

    def pending(self) -> frozenset[str]:
        """Return the handed off steps not yet marked ended."""
        with self.guard:
            return frozenset(
                name for name, event in self.handed.items() if not event.is_set() and name not in self.tracked
            )

    def handed_of(self, names: Iterable[str]) -> frozenset[str]:
        """Return the steps in ``names`` that a group of this pass handed off."""
        with self.guard:
            return frozenset(name for name in names if name in self.handed and name not in self.tracked)

    def settled(self, names: Iterable[str]) -> bool:
        """Return whether every handed off step in ``names`` was marked ended, dropped or not."""
        with self.guard:
            return all(self.handed[name].is_set() for name in names)

    def end(self, name: str, dropped: bool) -> None:
        """Mark handed off step ``name`` ended, ``dropped`` when it never ran or ran past its lane; ignore others."""
        with self.guard:
            if name not in self.handed:
                return
            if dropped:
                self.gone.add(name)
            self.handed[name].set()

    def ended(self, names: Iterable[str], timeout: float, required: Iterable[str] | None = None) -> bool:
        """Wait for every named step, rejecting loss only among required dependencies when supplied."""
        with self.guard:
            events = [self.handed[name] for name in set(names)]
        until = monotonic() + timeout
        if not all(event.wait(until - monotonic()) for event in events):
            return False
        with self.guard:
            return not self.gone.intersection(names if required is None else required)

    def detach(self, work: Callable[[], object]) -> None:
        """Start ``work`` under the caller's copied context on a daemon thread the pass joins when it ends."""
        ended = Event()
        thread = Thread(
            target=copy_context().run,
            args=(_detached, work, ended),
            name="tick-slow-lane",
            daemon=True,
        )
        self.later_done.append(ended)
        self.later.append(thread)
        thread.start()

    @property
    def parallel(self) -> bool:
        """Return whether steps and per agent work of this pass run concurrently."""
        return self.mode == PARALLEL

    def close(self) -> Deadline:
        """Start the closing lane's deadline of ``closing_s`` seconds on the first call and return it on every call."""
        with self.guard:
            if not self.closer:
                self.closer.append(Deadline.after(self.closing_s))
            return self.closer[0]

    def lane(self, name: str) -> Deadline:
        """Return the deadline of lane ``name``: the slow lane's, the closing lane's, else the critical lane's."""
        if name == CLOSING_LANE:
            return self.close()
        return self.slow if name == SLOW_LANE else self.critical


def reserved(critical_s: float) -> Mapping[str, float]:
    """Return the seconds each reserved step holds back at the end of a ``critical_s`` lane: its share of the lane."""
    return MappingProxyType({name: share * critical_s for name, share in RESERVE_SHARES.items()})


_ACTIVE: ContextVar[Pass | None] = ContextVar("tick_pass", default=None)


def active() -> Pass | None:
    """Return the pass running in this context, or None outside a pass."""
    return _ACTIVE.get()


class _Beat:
    """Call a heartbeat once, at the critical lane deadline or when the pass ends, whichever comes first."""

    def __init__(self, heartbeat: Callable[[], object], seconds: float) -> None:
        """Start the timer that writes the heartbeat at the critical lane deadline in the caller's context."""
        self._heartbeat, self._lock, self._done = heartbeat, Lock(), False
        self._timer = Timer(seconds, copy_context().run, (self.fire,))
        self._timer.daemon = True
        self._timer.start()

    def fire(self) -> None:
        """Write the heartbeat unless it was already written."""
        with self._lock:
            if self._done:
                return
            self._done = True
        self._heartbeat()

    def close(self) -> None:
        """Stop the timer and write the heartbeat if the pass ended before the critical lane deadline."""
        self._timer.cancel()
        self.fire()


def _detached(work: Callable[[], object], ended: Event) -> None:
    try:
        work()
    finally:
        ended.set()


def _finish_pass(current: Pass) -> None:
    for ended in current.later_done:
        ended.wait()
    current.steps.shutdown(wait=False, cancel_futures=True)
    if current.handoff is not None:
        current.handoff.shutdown(wait=False, cancel_futures=True)
    current.placer.shutdown(wait=False, cancel_futures=True)
    current.fans.shutdown(wait=False, cancel_futures=True)


def budget_slow(current: Pass, budgets: Mapping[str, float]) -> None:
    scheduled = current.slow_budgets
    if scheduled is None:
        return
    with current.guard:
        scheduled.update(budgets)
        current.slow.expires_at = max(current.slow.expires_at, current.slow_origin + sum(scheduled.values()))


@contextmanager
def running(
    mode: str = PARALLEL,
    workers: int = WORKERS,
    critical_s: float = CRITICAL_S,
    slow_s: float | None = None,
    heartbeat: Callable[[], object] | None = None,
    closing_s: float = CLOSING_S,
    reserves: Mapping[str, float] | None = None,
) -> Generator[Pass, None, None]:
    """Run one pass in ``mode``; a parallel pass writes ``heartbeat`` by the critical deadline without slow work and
    holds ``reserves`` back from the steps each reserved step needs, by default each step's share of ``critical_s``."""
    if mode not in (PARALLEL, SEQUENTIAL):
        raise ValueError(f"tick mode must be one of {PARALLEL}, {SEQUENTIAL}")
    if workers < 1:
        raise ValueError("a pass needs at least one worker")
    lanes = (Deadline.after(critical_s), Deadline.after(SLOW_S if slow_s is None else slow_s))
    slow_join = Deadline(lanes[1].expires_at, lanes[1].clock)
    current = Pass(
        mode,
        workers,
        *lanes,
        BoundedSemaphore(workers),
        ThreadPoolExecutor(max_workers=workers, thread_name_prefix="tick-step"),
        ThreadPoolExecutor(max_workers=workers, thread_name_prefix="tick-fan-out"),
        closing_s,
        reserved(critical_s) if reserves is None else reserves,
        handoff=_handoff(workers),
        slow_origin=slow_join.expires_at - SLOW_S,
        slow_budgets={} if slow_s is None else None,
    )
    token = _ACTIVE.set(current)
    beat = _Beat(heartbeat, critical_s) if heartbeat is not None and current.parallel else None
    try:
        yield current
    finally:
        closing = current.closer[0].remaining if current.closer else 0.0
        for thread in current.later:
            thread.join(max(slow_join.remaining, closing) + LATER_GRACE_S)
        if all(ended.is_set() for ended in current.later_done):
            _finish_pass(current)
        else:
            Thread(target=_finish_pass, args=(current,), name="tick-slow-cleanup", daemon=True).start()
        _ACTIVE.reset(token)
        if beat is not None:
            beat.close()


def fan_out(action: Callable[[Item], Found], items: Iterable[Item]) -> list[Found]:
    """Return ``action`` of each item in item order, run under copied context on the pass's shared worker slots.

    Every fan out of a pass shares its ``workers`` slots; a fan out started inside a fanned out action runs inline.
    """
    found, values = active(), list(items)
    if found is None or not found.parallel or len(values) < 2 or getattr(_FANNED, "inside", False):
        return [action(value) for value in values]
    futures: list[Future[Found]] = []
    try:
        for value in values:
            futures.append(found.fans.submit(copy_context().run, _slotted, found.slots, action, value))
        wait(futures)
        return [future.result() for future in futures]
    finally:
        for future in futures:
            future.cancel()


_FANNED = local()


def _slotted(slots: BoundedSemaphore, action: Callable[[Item], Found], value: Item) -> Found:
    """Return ``action`` of ``value`` while holding one of the pass's worker slots."""
    with slots:
        _FANNED.inside = True
        try:
            return action(value)
        finally:
            del _FANNED.inside


@contextmanager
def limit(resource: str) -> Generator[None, None, None]:
    """Hold one of the host's slots for ``resource`` calls while the block runs."""
    with _GATES[resource]:
        yield


class HostLock:
    """An exclusive lock shared by every swarm on the host through ``flock`` on one file."""

    def __init__(self, path: Path | Callable[[], Path]) -> None:
        """Lock the file at ``path``, or at the path the callable returns when the lock is taken."""
        self._path = path
        self._held = local()
        self._count = 0
        self._counting = Lock()

    def _file(self) -> Path:
        """Return the lock file path, creating its folder."""
        path = self._path() if callable(self._path) else self._path
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    def __enter__(self) -> "HostLock":
        """Block until no other holder on the host has the lock, then take it."""
        handle = self._file().open("a")
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        except BaseException:
            handle.close()
            raise
        stack: list[IO[str]] = getattr(self._held, "stack", [])
        self._held.stack = [*stack, handle]
        with self._counting:
            self._count += 1
        return self

    def __exit__(self, *exc: object) -> None:
        """Release the lock taken last in this thread."""
        handle: IO[str] = self._held.stack.pop()
        with self._counting:
            self._count -= 1
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        finally:
            handle.close()

    def locked(self) -> bool:
        """Return whether a thread of this process holds the lock."""
        with self._counting:
            return self._count > 0
