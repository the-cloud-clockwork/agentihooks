"""Live check that the CI lab's queue leases a branch's type check ahead of waiting units, a bounded number of places,
and a release gate ahead of both, asked of the installed code over made up units."""

from collections.abc import Callable, Mapping
from typing import Any

OLD = 100_000


class _Records:
    """The commands an enqueue and a read of the pending order use, in memory."""

    def __init__(self) -> None:
        self.scores: dict[str, float] = {}
        self.counter = 0
        self.answers: list[Any] = []

    def pipeline(self, transaction: bool = True) -> "_Records":
        return self

    def run_step(self, body: Callable[[Any], Any], _: object) -> None:
        self.answers.append(body(self))

    def execute(self) -> list[Any]:
        answers, self.answers = self.answers, []
        return answers

    def hgetall(self, _: str) -> dict[str, str]:
        return {}

    def hset(self, _: str, mapping: Mapping[str, object]) -> int:
        return len(mapping)

    def sadd(self, *_: str) -> int:
        return 1

    def incr(self, _: str) -> int:
        self.counter += 1
        return self.counter

    def zadd(self, _: str, scores: Mapping[str, float]) -> None:
        self.scores.update(scores)

    def zrange(self, _: str, first: int, last: int) -> list[str]:
        return sorted(self.scores, key=self.scores.__getitem__)


def kept() -> bool:
    """Whether a release gate's unit leases first, then a branch's type check, then the Semgrep unit an earlier branch
    waits for, and whether that unit still goes before a type check asked for long after it."""
    from scripts.ci_lab import queue
    from scripts.ci_lab.units import Priority, Unit

    records = _Records()
    jobs = queue.Queue(records)

    def ask(head: str, job: str, gate: bool = False) -> str:
        units = [Unit("static", job, (f"{job}/probe",))]
        needs = queue.charged(units, gate=gate)
        return jobs.enqueue(units, head, needs, rank=int(Priority.PULL_REQUEST))[0]

    waiting = ask("earlier", "semgrep")
    types = ask("later", "type-gate")
    release = ask("release", "semgrep", gate=True)
    records.counter += OLD
    late = ask("last", "type-gate")
    return jobs.pending() == [release, types, waiting, late]
