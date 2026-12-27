from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from functools import partial
from threading import Barrier, BrokenBarrierError, Lock
from typing import TYPE_CHECKING, cast
from unittest.mock import Mock

if TYPE_CHECKING:
    from scripts.ci_lab.checks import Output


@dataclass
class _Checks:
    ids: dict[str, int]
    barrier: Barrier = field(default_factory=lambda: Barrier(3))
    lock: Lock = field(default_factory=Lock)
    seeded: dict[str, int] = field(default_factory=dict[str, int])
    closed: Counter[str] = field(default_factory=Counter[str])
    active: int = 0
    peak: int = 0

    def seed(self, head: str, gate: str, run: str, run_id: int, status: str, shadow: bool) -> None:
        self.seeded[gate] = run_id

    def forget(self, head: str, gate: str, run: str, shadow: bool) -> None:
        raise AssertionError("an existing open check must be seeded")

    def post(self, head: str, gate: str, status: str, conclusion: str | None, output: Output, shadow: bool) -> int:
        with self.lock:
            self.active += 1
            self.peak = max(self.peak, self.active)
        try:
            self.barrier.wait(timeout=10)
            with self.lock:
                if (status, conclusion) == ("completed", "cancelled"):
                    self.closed[gate] += 1
            return self.ids[gate]
        finally:
            with self.lock:
                self.active -= 1


def check() -> bool:
    from scripts.ci_lab import scheduler
    from scripts.ci_lab.checks import Output

    ids = {"lint": 1, "format": 2, scheduler.REQUIRED: 3}
    state = scheduler.State(
        run="old-grade",
        repo="https://github.com/probe/lab",
        head="a" * 40,
        base="b" * 40,
        tier=int(scheduler.Priority.PULL_REQUEST),
        lane="feature",
        tree="d" * 40,
        grader="c" * 40,
        flags=scheduler.Flags(),
        outputs={},
        skipped=[],
        gates={"lint": [], "format": []},
        superseded=True,
        posted={gate: ["queued", None] for gate in ids},
        runs=ids.copy(),
    )
    poster = _Checks(ids)
    engine = Mock(spec=scheduler.Scheduler)
    engine.held = defaultdict[str, int](int)
    engine.ports = Mock(checks=Mock(return_value=poster))
    engine._output.return_value = Output("closed", "", (), state.run, state.grader, "")
    probe = cast(scheduler.Scheduler, engine)
    engine._post_old.side_effect = partial(scheduler.Scheduler._post_old, probe)
    try:
        scheduler.Scheduler._post(probe, state, 1000)
        scheduler.Scheduler._post(probe, state, 2000)
    except BrokenBarrierError:
        return False
    return (
        poster.peak == 3
        and poster.closed == Counter(ids.keys())
        and poster.seeded == ids == state.runs
        and state.posted == {gate: ["completed", "cancelled"] for gate in ids}
    )
