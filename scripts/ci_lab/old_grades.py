"""The old grades a restarted scheduler finds live, looked at once in small parts after the work of its passes, and the
rounds that then look at its live pull request grades every `ROUND_MS`.

`Sweep.begin` names the grades live before the first pass. `Sweep.part` runs at the end of every pass until it is
through: it retires the promotion work of pushes that named no branch, then the pull request grades whose head nothing
wants. A part looks at `PER_PASS` grades, or at the share that ends the sweep in `PASSES` passes when that is more.

A push of an agent is a head with no branch, so a newer push of its branch supersedes nothing: the rounds retire it. A
round lists the wanted heads beside the pass and retires `ROUND_PER_PASS` dead grades a pass, or the share that ends it
in `ROUND_PASSES` passes when that is more.
"""

from __future__ import annotations

import json
import math
from collections import defaultdict
from collections.abc import Callable, Mapping
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from scripts.ci_lab import pass_times, retired_checks, stale_heads
from scripts.ci_lab.waiting_heads import WAITING

if TYPE_CHECKING:
    from scripts.ci_lab.scheduler import Scheduler

PER_PASS = 8
PASSES = 10
ROUND_MS = 180_000
ROUND_PER_PASS = 2
ROUND_PASSES = 3

Origins = Mapping[str, Mapping[str, Any]]
Listing = tuple[dict[str, frozenset[str]], list[str]]
Wanted = Callable[[str, frozenset[str]], frozenset[str]]


@dataclass(frozen=True)
class Ports:
    """What the sweep asks of the scheduler: its origins by run, the runs whose summary names no branch, and how to
    drop the pending jobs of a head and forget a run."""

    engine: Scheduler
    origins: Callable[[], dict[str, dict[str, Any]]]
    branchless: Callable[[], set[str]]
    drop_pending: Callable[[str, Callable[[str], list[str]]], list[str]]
    forget: Callable[[str], None]


class Sweep:
    """The one time sweep of a scheduler's old grades and the rounds over its live ones that follow."""

    def __init__(self, ports: Ports) -> None:
        self.ports = ports
        self.old: frozenset[str] | None = None
        self.pushes: list[str] = []
        self.pulls: list[tuple[str, str, str]] | None = None
        self.passes_left = PASSES
        self.pool = ThreadPoolExecutor(1)
        self.due_ms: int | None = None
        self.looked: dict[str, Mapping[str, Any]] = {}
        self.heads: Mapping[str, frozenset[str]] = {}
        self.listing: Future[Listing] | None = None
        self.share = 0

    @pass_times.step("sweep")
    def begin(self, live: Callable[[], set[str]]) -> None:
        """Name the live grades as the old ones, on the first pass only."""
        if self.old is None:
            self.old = frozenset(live())

    @pass_times.step("sweep")
    def part(self, now_ms: int = 0) -> list[str]:
        """Look at the next old grades, pushes that named no branch first and the grades of one head together. The first
        part also drops the waiting heads of such pushes. A store error leaves the part to the next pass, where a grade
        already forgotten is passed over. Once the old grades are through, the rounds over the live ones follow."""
        waiting = 0
        if self.pulls is None:
            waiting = self._drop_waiting()
            self._name_grades()
        pulls = self.pulls or []
        if not (waiting or self.pushes or pulls):
            return self._round(now_ms)
        size = max(PER_PASS, math.ceil((len(self.pushes) + len(pulls)) / self.passes_left))
        pushes = self.pushes[:size]
        end = size - len(pushes)
        while 0 < end < len(pulls) and pulls[end][:2] == pulls[end - 1][:2]:
            end += 1
        actions = [*self._retire_pushes(pushes, waiting), *self._retire_heads([run for *_, run in pulls[:end]])]
        self.pushes, self.pulls = self.pushes[len(pushes) :], pulls[end:]
        self.passes_left -= 1
        return actions

    def _drop_waiting(self) -> int:
        """Drop every waiting promotion head whose lane is the head itself and count them."""
        client = self.ports.engine.client
        held = {name: json.loads(raw) for name, raw in client.hgetall(WAITING).items()}
        names = sorted(
            name
            for name, entry in held.items()
            if stale_heads.branchless(
                entry["request"]["tier"], entry["lane"], entry["request"]["head"], entry.get("ref", "")
            )
        )
        if names:
            client.hdel(WAITING, *names)
        return len(names)

    def _name_grades(self) -> None:
        """Name the grades to look at: the promotion grades whose summary names no branch, one the first pass started
        from a waiting head of such a push included, since intake takes no new one, and, with a listing port,
        the old pull request grades with no grade ref, by repository and head."""
        origins = self.ports.origins()
        self.pushes = sorted(self.ports.branchless() & origins.keys())
        listed = self.old if self.old and self.ports.engine.ports.wanted is not None else frozenset[str]()
        self.pulls = sorted(
            (origin["repo"], origin["head"], run)
            for run, origin in origins.items()
            if run in listed and stale_heads.plain(origin)
        )

    def _retire_pushes(self, runs: list[str], waiting: int) -> list[str]:
        """Retire the live promotion grades of the runs and count them with the waiting heads dropped in one line."""
        origins = self.ports.origins()
        gone = {run: (origins[run]["repo"], origins[run]["head"]) for run in runs if run in origins}
        dropped, refused = 0, list[str]()

        def unnamed(repo: str, head: str) -> str:
            return "the push that asked for it named no branch"

        for _, units, refusals in self._retire(origins, gone, unnamed):
            dropped += units
            refused += refusals
        return [stale_heads.unbranched(waiting, len(gone), dropped), *refused] if waiting or gone else []

    def _retire_heads(self, runs: list[str]) -> list[str]:
        """List the wanted heads of the live pull request grades among the runs and retire the others in one pass."""
        wanted = self.ports.engine.ports.wanted
        if wanted is None or not runs:
            return []
        origins = self.ports.origins()
        looked = {run: origins[run] for run in runs if run in origins}
        heads, failed = self._list(wanted, looked)
        return [*failed, *self._end(origins, looked, heads)]

    def _list(self, wanted: Wanted, looked: Origins) -> Listing:
        """Return the wanted heads of each repository of the grades, asked once for all its heads together, and one line
        for each listing that failed. It reads nothing of the scheduler, so it may run beside a pass."""
        heads: dict[str, frozenset[str]] = {}
        failed: list[str] = []
        for repo in stale_heads.repositories(looked):
            try:
                heads[repo] = wanted(repo, stale_heads.looked_at(looked, repo))
            except OSError as error:
                failed.append(f"cannot list the wanted heads of {repo}: {error}")
        return heads, failed

    def _end(self, origins: Origins, looked: Origins, heads: Mapping[str, frozenset[str]]) -> list[str]:
        """Close each of the grades looked at whose head is neither an open pull request head nor a branch head: the run
        is forgotten, its open checks end as cancelled and the pending jobs of its head are dropped unless another live
        grade of any repository grades that head. A repository with no listing keeps its grades, and each listed one gets
        one line counting the heads listed, its grades looked at, the grades retired and the pending units dropped."""
        gone = stale_heads.stale(looked, heads)
        units: defaultdict[str, int] = defaultdict(int)
        actions: list[str] = []

        def unwanted(repo: str, head: str) -> str:
            return f"{head} is no branch head or open pull request head of {repo}"

        for run, dropped, refused in self._retire(origins, gone, unwanted):
            repo, head = gone[run]
            units[repo] += dropped
            actions += [f"retired {run}: {unwanted(repo, head)}, dropped {dropped} pending units", *refused]
        listed = [repo for repo in stale_heads.repositories(looked) if repo in heads]
        return [*actions, *(stale_heads.listed(repo, len(heads[repo]), looked, gone, units[repo]) for repo in listed)]

    def _round(self, now_ms: int) -> list[str]:
        """Begin the next round when it is due, a listing beside the pass of the wanted heads of the grades live now, or
        go on with the one under way: once its listing ended, retire its dead grades in parts until the next round is
        due. Only the grades named before the listing are judged by it, so a head that came later stays.
        A store error leaves the part to the next pass."""
        if self.due_ms is None:
            self.due_ms = now_ms + ROUND_MS
        if self.listing is not None:
            if not self.listing.done():
                return []
            listing, asked = self.listing, self.looked
            self.listing, self.looked, self.share = None, {}, 0
            self.heads, failed = listing.result()
            self.looked = asked
            return [*failed, *self._round_part()]
        if now_ms < self.due_ms:
            return self._round_part() if self.looked else []
        wanted = self.ports.engine.ports.wanted
        if wanted is not None:
            self.due_ms = now_ms + ROUND_MS
            self.looked = {run: origin for run, origin in self.ports.origins().items() if stale_heads.plain(origin)}
            self.listing = self.pool.submit(self._list, wanted, self.looked) if self.looked else None
        return []

    def _round_part(self) -> list[str]:
        """Look at the grades of the round still live, all but the dead ones past the share of a pass, which wait."""
        origins = self.ports.origins()
        looked = {run: origin for run, origin in self.looked.items() if run in origins}
        dead = sorted(stale_heads.stale(looked, self.heads))
        self.share = self.share or max(ROUND_PER_PASS, math.ceil(len(dead) / ROUND_PASSES))
        later = set(dead[self.share :])
        actions = self._end(origins, {run: looked[run] for run in looked if run not in later}, self.heads)
        self.looked = {run: looked[run] for run in later}
        return actions

    def _retire(
        self, origins: Origins, gone: Mapping[str, tuple[str, str]], reason: Callable[[str, str], str]
    ) -> list[tuple[str, int, list[str]]]:
        """Forget each run in run order after ending its open checks as cancelled, and return it with the pending jobs
        dropped, none for a head another live grade grades, and the posts refused."""
        engine = self.ports.engine
        kept = {origin["head"] for run, origin in origins.items() if run not in gone}
        retired: list[tuple[str, int, list[str]]] = []
        for run, (repo, head) in sorted(gone.items()):
            refused = retired_checks.cancel(engine, run, reason(repo, head), gone)
            dropped = [] if head in kept else self.ports.drop_pending(head, engine.queue.drop)
            self.ports.forget(run)
            retired.append((run, len(dropped), refused))
        return retired
