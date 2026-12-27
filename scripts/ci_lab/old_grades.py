"""The old grades a restarted scheduler finds live, looked at once in small parts after the work of its passes.

`Sweep.begin` names the grades live before the first pass. `Sweep.part` runs at the end of every pass until it is
through: it retires the promotion work of pushes that named no branch, then the pull request grades whose head nothing
wants. A part looks at `PER_PASS` grades, or at the share that ends the sweep in `PASSES` passes when that is more.
"""

from __future__ import annotations

import json
import math
from collections import defaultdict
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from scripts.ci_lab import pass_times, retired_checks, stale_heads
from scripts.ci_lab.waiting_heads import WAITING

if TYPE_CHECKING:
    from scripts.ci_lab.scheduler import Scheduler

PER_PASS = 8
PASSES = 10

Origins = Mapping[str, Mapping[str, Any]]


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
    """The one time sweep of a scheduler's old grades."""

    def __init__(self, ports: Ports) -> None:
        self.ports = ports
        self.old: frozenset[str] | None = None
        self.pushes: list[str] = []
        self.pulls: list[tuple[str, str, str]] | None = None
        self.passes_left = PASSES

    @pass_times.step("sweep")
    def begin(self, live: Callable[[], set[str]]) -> None:
        """Name the live grades as the old ones, on the first pass only."""
        if self.old is None:
            self.old = frozenset(live())

    @pass_times.step("sweep")
    def part(self) -> list[str]:
        """Look at the next old grades, pushes that named no branch first and the grades of one head together. The first
        part also drops the waiting heads of such pushes. A store error leaves the part to the next pass, where a grade
        already forgotten is passed over."""
        waiting = 0
        if self.pulls is None:
            waiting = self._drop_waiting()
            self._name_grades()
        pulls = self.pulls or []
        if not (waiting or self.pushes or pulls):
            return []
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
        """Close each of the live pull request grades whose head is neither an open pull request head nor a branch
        head, listing the wanted heads of each of their repositories once and never asking about one head: the run is
        forgotten, its open checks end as cancelled and the pending jobs of its head are dropped unless another live
        grade of any repository grades that head. A listing that fails retires nothing of that repository and is named
        in the actions, and each listed repository gets one line counting the heads listed, its grades looked at, the
        grades retired and the pending units dropped."""
        wanted = self.ports.engine.ports.wanted
        if wanted is None or not runs:
            return []
        origins = self.ports.origins()
        looked = {run: origins[run] for run in runs if run in origins}
        actions: list[str] = []
        heads: dict[str, frozenset[str]] = {}
        for repo in stale_heads.repositories(looked):
            try:
                heads[repo] = wanted(repo, stale_heads.looked_at(looked, repo))
            except OSError as error:
                actions.append(f"cannot list the wanted heads of {repo}: {error}")
        gone = stale_heads.stale(looked, heads)
        units: defaultdict[str, int] = defaultdict(int)

        def unwanted(repo: str, head: str) -> str:
            return f"{head} is no branch head or open pull request head of {repo}"

        for run, dropped, refused in self._retire(origins, gone, unwanted):
            repo, head = gone[run]
            units[repo] += dropped
            actions += [f"retired {run}: {unwanted(repo, head)}, dropped {dropped} pending units", *refused]
        return [*actions, *(stale_heads.listed(repo, len(heads[repo]), looked, gone, units[repo]) for repo in heads)]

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
