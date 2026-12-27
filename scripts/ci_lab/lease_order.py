"""The order in which workers lease the lab's pending jobs: dev before pull requests, which keep a share of the places."""

from bisect import bisect_left
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from itertools import chain
from operator import itemgetter
from threading import Lock

from scripts.ci_lab.queue_steps import BACKFILL, BAND, PROMOTION, PULL_REQUEST, place, score

__all__ = ["SHARE", "Turns"]

SHARE = 4
GATED = score(0, PULL_REQUEST) - 3 * BAND // 4
PULLS = score(0, PULL_REQUEST) - 5 * BAND // 16
DEV = score(0, PULL_REQUEST) + 5 * BAND // 8
LATER = score(0, BACKFILL) - 5 * BAND // 16

Placed = tuple[str, float]


@dataclass
class Turns:
    """The places release gate, merge group and dev push jobs took since a pull request job last got one, counted to
    the one that is the pull requests' turn. A restart starts at none."""

    passed: int = 0
    lock: Lock = field(default_factory=Lock)

    def ordered(self, order: Sequence[Placed]) -> Iterator[Placed]:
        """Yield jobs sorted by score as workers lease them: hotfix jobs, then those of a release gate, a merge group
        and a dev push with every SHARE-th place for a pull request job, then the rest. Each class keeps its order, and
        where one side ends the other takes every place."""
        gated, pulls, dev, later = (bisect_left(order, cut, key=itemgetter(1)) for cut in (GATED, PULLS, DEV, LATER))
        yield from order[:gated]
        yield from self._shared(chain(order[gated:pulls], order[dev:later]), iter(order[pulls:dev]))
        yield from order[later:]

    def _shared(self, ahead: Iterator[Placed], pulled: Iterator[Placed]) -> Iterator[Placed]:
        turn = self.passed
        while True:
            now, other = (pulled, ahead) if turn % SHARE == SHARE - 1 else (ahead, pulled)
            if (job := next(now, None)) is None:
                yield from other
                return
            yield job
            turn += 1

    def took(self, rank: int, lag: int) -> None:
        """Count a granted job by its class and lead; a hotfix or backfill job takes no turn."""
        at, behind = place(rank, lag)
        with self.lock:
            if behind:
                self.passed = 0
            elif PULL_REQUEST <= at <= PROMOTION:
                self.passed = min(self.passed + 1, SHARE - 1)
