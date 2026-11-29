from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass

from scripts.ci_lab.audit import Cached, Regrade
from scripts.ci_lab.objects import Objects
from scripts.ci_lab.queue import Queue
from scripts.ci_lab.scheduler import State
from scripts.ci_lab.store import Store
from scripts.ci_lab.units import Priority, Unit


@dataclass(frozen=True)
class Execution:
    queue: Queue
    store: Store
    objects: Objects
    wait: Callable[[], None]
    run: str


@dataclass
class Lab:
    source: State
    expected: Sequence[Unit]
    execution: Execution

    def suite(self, head: str) -> tuple[Cached, ...]:
        raise NotImplementedError

    def hits(self, day: str) -> tuple[Cached, ...]:
        raise NotImplementedError

    def grade(self, units: Sequence[Cached], tier: Priority) -> Regrade:
        raise NotImplementedError
