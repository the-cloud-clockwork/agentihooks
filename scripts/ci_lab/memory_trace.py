from __future__ import annotations

import os
import sys
import threading
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from types import FrameType
from typing import cast

MIB = 1024**2
WARNING = 2048 * MIB
INTERVAL = 0.1
REST = 10


@dataclass(frozen=True)
class Reading:
    parent: int
    children: int
    tree: int

    def highest(self, other: Reading) -> Reading:
        return Reading(max(self.parent, other.parent), max(self.children, other.children), max(self.tree, other.tree))

    def line(self) -> str:
        return f"parent {self.parent // MIB} MiB, children {self.children // MIB} MiB, tree {self.tree // MIB} MiB"


def _text(path: Path) -> str | None:
    try:
        return path.read_text()
    except OSError:
        return None


def _sizes(folder: Path) -> tuple[int, int] | None:
    text = _text(folder / "smaps_rollup")
    if text is None:
        return None
    values: dict[str, int] = {}
    for row in text.splitlines():
        key, _, rest = row.partition(":")
        if key in ("Rss", "Pss"):
            values[key] = int(rest.split()[0]) * 1024
    return (values["Rss"], values["Pss"]) if "Rss" in values and "Pss" in values else None


def read(pid: int | None = None, proc: Path = Path("/proc")) -> Reading | None:
    parent = os.getpid() if pid is None else pid
    own = _sizes(proc / str(parent))
    if own is None:
        return None
    resident, total = own
    children, seen, pending = 0, {parent}, [parent]
    while pending:
        folder = proc / str(pending.pop())
        for task in (folder / "task").glob("*/children"):
            for name in (_text(task) or "").split():
                child = int(name)
                if child in seen:
                    continue
                seen.add(child)
                pending.append(child)
                if held := _sizes(proc / name):
                    children += held[0]
                    total += held[1]
    return Reading(resident, children, total)


@dataclass(frozen=True)
class NoteStats:
    manifest: str
    count: int
    total_bytes: int
    max_outside: int
    max_tests: int

    def line(self) -> str:
        return (
            f"manifest={self.manifest} count={self.count} bytes={self.total_bytes} "
            f"max_outside={self.max_outside} max_tests={self.max_tests}"
        )


def _stack(frame: FrameType | None) -> str:
    found: list[str] = []
    while frame is not None and len(found) < 16:
        found.append(f"{frame.f_code.co_name}@{Path(frame.f_code.co_filename).name}:{frame.f_lineno}")
        frame = frame.f_back
    return " <- ".join(found)


def _stacks() -> str:
    frames = cast(dict[int, FrameType], getattr(sys, "_current_frames")())
    try:
        return " | ".join(f"{thread}: {_stack(frame)}" for thread, frame in sorted(frames.items()))
    finally:
        frames.clear()


@dataclass
class Work:
    name: str
    parent: Work | None = None
    peak: Reading | None = None
    parts: dict[str, Reading | None] = field(default_factory=dict)
    notes: NoteStats | None = None

    def include(self, held: Reading) -> None:
        self.peak = held if self.peak is None else self.peak.highest(held)


class Trace:
    def __init__(
        self, reader: Callable[[], Reading | None] = read, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self.reader, self.clock = reader, clock
        self.lock = threading.RLock()
        self.active: dict[int, Work] = {}
        self.current: ContextVar[Work | None] = ContextVar("lab_memory_work", default=None)
        self.reading = threading.Lock()
        self.due = float("-inf")
        self.above = False

    def note(self, summary: NoteStats) -> None:
        with self.lock:
            work = self.current.get()
            while work is not None:
                work.notes = summary
                work = work.parent

    def sample(self) -> None:
        """Read the memory for the steps active from the start of the reading to its end. One thread reads at a time and
        a thread that meets it goes on, and the next reading comes REST times as long after one as it took."""
        if not self.reading.acquire(blocking=False):
            return
        try:
            began = self.clock()
            with self.lock:
                active = dict(self.active)
            if not active or began < self.due:
                return
            held = self.reader()
            ended = self.clock()
            self.due = max(began + INTERVAL, ended + REST * (ended - began))
            if held is not None:
                self._include(held, active)
        finally:
            self.reading.release()

    def _include(self, held: Reading, active: dict[int, Work]) -> None:
        with self.lock:
            for key, work in active.items():
                if self.active.get(key) is work:
                    work.include(held)
        above = held.tree >= WARNING
        if above and not self.above:
            names = ", ".join(sorted({work.name for work in active.values()}))
            notes = (
                " | ".join(sorted({noted.line() for work in active.values() if (noted := work.notes) is not None}))
                or "none"
            )
            print(
                f"scheduler memory past 2048 MiB: {held.line()}; active: {names}; "
                f"notes: {notes}; Python stacks: {_stacks()}",
                file=sys.stderr,
                flush=True,
            )
        self.above = above

    @contextmanager
    def watching(self, name: str) -> Generator[Work]:
        parent = self.current.get()
        work = Work(name, parent, notes=None if parent is None else parent.notes)
        token = self.current.set(work)
        with self.lock:
            self.active[id(work)] = work
        self.sample()
        try:
            yield work
        finally:
            self.sample()
            self.current.reset(token)
            with self.lock:
                self.active.pop(id(work))
                if work.parent is not None:
                    root = work.parent
                    while root.parent is not None:
                        root = root.parent
                    previous = root.parts.get(name)
                    if work.peak is not None:
                        root.parts[name] = work.peak if previous is None else previous.highest(work.peak)
                    else:
                        root.parts.setdefault(name, None)

    @contextmanager
    def part(self, name: str) -> Generator[None]:
        if self.current.get() is None:
            yield
        else:
            with self.watching(name):
                yield

    def line(self, work: Work | None = None) -> str:
        self.sample()
        work = self.current.get() if work is None else work
        with self.lock:
            if work is None or work.peak is None:
                return ""
            parts = "; ".join(
                f"{name}: {held.line() if held is not None else 'not sampled'}"
                for name, held in sorted(work.parts.items())
            )
            return f"; sampled peak: {work.peak.line()}" + (f"; step peaks: {parts}" if parts else "")


TRACE = Trace()


def note(summary: NoteStats) -> None:
    TRACE.note(summary)


@contextmanager
def watching(name: str) -> Generator[Work]:
    with TRACE.watching(name) as work:
        yield work


@contextmanager
def part(name: str) -> Generator[None]:
    with TRACE.part(name):
        yield


def line(work: Work | None = None) -> str:
    return TRACE.line(work)
