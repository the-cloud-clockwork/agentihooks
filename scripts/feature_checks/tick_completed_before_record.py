from collections.abc import Callable
from dataclasses import dataclass
from threading import Event, Thread, current_thread
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import patch

from scripts.swarm import naming, timing
from scripts.tick import engine, pool
from scripts.tick.deadline import Deadline
from scripts.tick.step import Context, Domain, Lane, Result, View, Write


@dataclass
class Step:
    name: str
    action: Callable[[Context], Result]
    needs: frozenset[str] = frozenset()
    lane: Lane = Lane("tick")
    group: str = "timing record proof"
    budget_s: float = 5.0
    interval_s: float = 0.0
    reads: frozenset[Domain] = frozenset()
    writes: frozenset[Domain] = frozenset()
    effects: frozenset[str] = frozenset()
    feature: str = ""

    def run(self, ctx: Context) -> Result:
        return self.action(ctx)


def _read(domain: Domain, key: str) -> object | None:
    return None


def _context() -> Context:
    return Context(cast(View, SimpleNamespace(read=_read)), Deadline.after(10.0))


def _played(mode: str) -> bool:
    release, recording = Event(), Event()
    workers: list[Thread] = []
    applied: list[Write] = []
    later: list[tuple[engine.StepRecord, ...]] = []
    domain = Domain("timing record proof")
    write = Write(domain, "finished", True)
    slug = naming.build("engineer", "abc123", 1)

    def work(ctx: Context) -> Result:
        workers.append(current_thread())
        if mode == "cut":
            release.wait(10.0)
        if mode == "error":
            raise ValueError("work failed")
        return Result((write,))

    def record(store: Any, slug: str, row: dict[str, Any], nested: object = ()) -> None:
        if row["step"] != "work":
            return
        recording.set()
        if mode == "blocked":
            release.wait(10.0)
        if mode in {"failure", "error"}:
            raise OSError("record failed")

    def apply(found: Write) -> list[str]:
        applied.append(found)
        return ["applied"]

    steps = (
        Step("work", work, writes=frozenset({domain})),
        Step("follow", lambda ctx: Result(), needs=frozenset({"work"}), lane=Lane("slow")),
    )
    with patch.object(timing, "append_step", side_effect=record), timing.tick(slug, object()):
        try:
            with pool.running(critical_s=0.3, slow_s=5.0, reserves={}):
                first = engine.run_graph(steps, _context(), {domain: apply}, later.append)
                if mode == "cut":
                    release.set()
            records = {row.name: row for row in (*first, *(row for batch in later for row in batch))}
            if not (recording.wait(5.0) and _passed(mode, records, applied, write)):
                return False
            return mode != "blocked" or engine.run_step(steps[0], _context()).outcome == engine.OK
        finally:
            release.set()
            for worker in workers:
                worker.join(10.0)


def _passed(mode: str, records: dict[str, engine.StepRecord], applied: list[Write], write: Write) -> bool:
    if mode == "cut":
        return records["work"].cut and not applied and records["follow"].skipped
    if mode == "error":
        return records["work"].error == "builtins.ValueError" and records["work"].result is None
    return records["work"].outcome == engine.OK and applied == [write] and records["follow"].outcome == engine.OK


def completed() -> bool:
    return all(_played(mode) for mode in ("blocked", "cut", "failure", "error"))
