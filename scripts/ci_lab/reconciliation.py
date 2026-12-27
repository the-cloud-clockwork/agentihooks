"""The lab scheduler's reconciliation of open pull request, plant branch and gate heads no head event reached it with.

`due` and `recent` and `fresh` are the pure bounds of a reconciliation: its cadence, which listed pull requests are
candidates by how recently they were updated, and which candidate's commit is recent enough to take in. A
`Reconciliation` holds the time of its last pass and the commit dates it has already read, and its `run` method is
the one call a scheduler pass makes, with the pull request reader the scheduler holds on that pass.
"""

from collections.abc import Callable, Iterable, Mapping
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol

from scripts.ci_lab.git_auth import GITHUB
from scripts.ci_lab.intake import RECONCILE, reconcile, slug
from scripts.ci_lab.webhooks import GATE, PLANT, HeadEvent

CADENCE_MS = 120_000
RECENT_MS = 3_600_000
FRESH_MS = 86_400_000
ASKED_MS = 180_000
PER_PASS = 4
PLANT_READS = 20

Tip = tuple[str, str, str]
Found = tuple[list[HeadEvent], list[str]]


class Reader(Protocol):
    """The reader a reconciliation needs: every open pull request of a repository, the committer date of one of its
    commits, the head of each plant branch by ref, the time and actor of the push that left a head on a ref, and the
    start and head event of each gate run in progress."""

    def __call__(self, repo: str) -> list[Mapping[str, Any]]: ...

    def committed(self, repo: str, sha: str) -> datetime: ...

    def plants(self, repo: str) -> dict[str, str]: ...

    def pushed(self, repo: str, ref: str, sha: str) -> tuple[datetime, str]: ...

    def gates(self, repo: str) -> list[tuple[datetime, HeadEvent]]: ...


class Known(Protocol):
    """Whether the lab knows a head of a repository, or, given a gate lane, whether it knows the head as a gate."""

    def __call__(self, repo: str, head: str, lane: str = "", /) -> bool: ...


def due(last_ms: int | None, now_ms: int) -> bool:
    """Whether a reconciliation is due: never run before, or run at least `CADENCE_MS` ago."""
    return last_ms is None or now_ms - last_ms >= CADENCE_MS


def _updated_ms(pull: Mapping[str, Any]) -> int:
    return int(datetime.fromisoformat(pull["updated_at"]).timestamp() * 1000)


def recent(pulls: Iterable[Mapping[str, Any]], now_ms: int) -> list[Mapping[str, Any]]:
    """Return the listed pull requests updated within `RECENT_MS` of `now_ms`, most recently updated first."""
    dated = sorted(((_updated_ms(pull), pull) for pull in pulls), key=lambda pair: -pair[0])
    return [pull for updated, pull in dated if now_ms - updated <= RECENT_MS]


def fresh(committed_ms: int, now_ms: int) -> bool:
    """Whether a commit committed at `committed_ms` is within `FRESH_MS` of `now_ms`."""
    return now_ms - committed_ms <= FRESH_MS


def _listed(reader: Reader, served: frozenset[str]) -> tuple[list[Mapping[str, Any]], list[str]]:
    """Return the open pull requests of the served repositories and one line for each listing that failed."""
    pulls: list[Mapping[str, Any]] = []
    lines: list[str] = []
    for repo in sorted(served):
        try:
            pulls.extend(reader(repo))
        except OSError as error:
            lines.append(f"cannot list the open pull requests of {repo}: {error}")
    return pulls, lines


def line(event: HeadEvent) -> str:
    """Return the line a scheduler prints for a reconciled head, naming its pull request when it has one."""
    pull = f"#{event.pull_number}" if event.pull_number else ""
    return f"reconciled {event.head} of {event.repo}{pull}: no head event reached the lab"


def gate_lane(event: HeadEvent) -> str:
    """Return the lane of a gate head, empty for any other head: every gate head was a push to dev before, so only its
    lane tells whether the lab knows it as a gate."""
    return event.lane if event.event == GATE else ""


def gates(reader: Reader, now_ms: int, served: frozenset[str], known: Known) -> Found:
    """Return the heads of the gate runs started at least `ASKED_MS` ago that the lab does not know as gates, each once,
    and one line for each listing that failed. A younger run's own event is still on its way."""
    taken: dict[tuple[str, str], HeadEvent] = {}
    lines: list[str] = []
    for repo in sorted(served):
        try:
            listed = reader.gates(repo)
        except OSError as error:
            lines.append(f"cannot list the gate runs of {repo}: {error}")
            continue
        for started, event in listed:
            asked = now_ms - int(started.timestamp() * 1000) >= ASKED_MS
            if asked and not known(event.repo, event.head, gate_lane(event)):
                taken.setdefault((event.repo, event.head), event)
    return list(taken.values()), lines


@dataclass
class PlantPushes:
    """The pushes read of the plant branch heads still listed, by repository, ref and head, each with its time and its
    actor, and the heads whose push could not be read, which are read after the others."""

    pushes: dict[Tip, tuple[int, str]] = field(default_factory=dict[Tip, tuple[int, str]])
    failed: set[Tip] = field(default_factory=set[Tip])

    def run(
        self, reader: Reader, now_ms: int, served: frozenset[str], known: Callable[[str, str], bool]
    ) -> tuple[list[HeadEvent], list[str]]:
        """Return the events of up to `PER_PASS` plant heads pushed within `FRESH_MS` that `known(repo, head)` does not
        hold, newest push first, and one line for each read that failed. The push dates a plant, whose commit carries a
        fixed date, and names its actor."""
        tips, lines = self._listed(reader, served)
        lines += self._read(reader, tips)
        pushed = [(*self.pushes[tip], tip) for tip in tips if tip in self.pushes]
        taken: dict[tuple[str, str], HeadEvent] = {}
        for pushed_ms, actor, (repo, _, head) in sorted(pushed, reverse=True):
            if len(taken) == PER_PASS or not fresh(pushed_ms, now_ms):
                break
            url = f"{GITHUB}{repo}"
            if (url, head) not in taken and not known(url, head):
                taken[url, head] = HeadEvent(PLANT, url, head, "", actor, RECONCILE)
        return list(taken.values()), lines

    def _listed(self, reader: Reader, served: frozenset[str]) -> tuple[list[Tip], list[str]]:
        """Return the plant branch heads of the served repositories and one line for each listing that failed; the
        pushes of a head a listing no longer holds are forgotten."""
        tips: list[Tip] = []
        lines: list[str] = []
        for repo in sorted(served):
            try:
                listed = [(repo, ref, head) for ref, head in reader.plants(repo).items()]
            except OSError as error:
                lines.append(f"cannot list the plant branches of {repo}: {error}")
                continue
            tips += listed
            for tip in [tip for tip in self.pushes if tip[0] == repo and tip not in listed]:
                del self.pushes[tip]
        self.failed.intersection_update(tips)
        return tips, lines

    def _read(self, reader: Reader, tips: list[Tip]) -> list[str]:
        """Read the pushes of up to `PLANT_READS` heads not read yet and return the line of the first that fails, which
        ends the reads of the pass, since each can wait a whole request timeout."""
        unread = sorted((tip for tip in tips if tip not in self.pushes), key=self.failed.__contains__)
        for tip in unread[:PLANT_READS]:
            repo, ref, head = tip
            try:
                at, actor = reader.pushed(repo, ref, head)
            except OSError as error:
                self.failed.add(tip)
                return [f"cannot read the push of {head} to {ref} of {repo}: {error}"]
            self.pushes[tip] = (int(at.timestamp() * 1000), actor)
            self.failed.discard(tip)
        return []


@dataclass
class Reconciliation:
    """The time of a lab scheduler's last reconciliation, the commit times of the heads it is weighing, by repository
    and head, and the pushes of the plant branch heads.

    With `beside`, `run` searches on one thread, one search at a time, and a later call returns what it found. Only
    that thread then touches the commit times and the pushes."""

    beside: bool = False
    last_ms: int | None = None
    commits: dict[tuple[str, str], int] = field(default_factory=dict)
    plants: PlantPushes = field(default_factory=PlantPushes)
    pool: ThreadPoolExecutor = field(default_factory=lambda: ThreadPoolExecutor(1))
    searching: Future[Found] | None = None

    def run(self, reader: Reader, now_ms: int, served: frozenset[str], known: Known) -> Found:
        """Return the head events one scheduler pass takes in and the lines it prints: those of the reconciliation
        that is due or, with `beside`, of the search an earlier pass started, once it ended. A head the lab came to know
        while that search ran is left out, and the error that ended a search is raised here."""
        if self.searching is not None:
            return self._ended(self.searching, known)
        if not due(self.last_ms, now_ms):
            return [], []
        self.last_ms = now_ms
        if not self.beside:
            return self._search(reader, now_ms, served, known)
        self.searching = self.pool.submit(self._search, reader, now_ms, served, known)
        return [], []

    def _ended(self, searching: Future[Found], known: Known) -> Found:
        if not searching.done():
            return [], []
        self.searching = None
        events, lines = searching.result()
        return [event for event in events if not known(event.repo, event.head, gate_lane(event))], lines

    def _search(self, reader: Reader, now_ms: int, served: frozenset[str], known: Known) -> Found:
        """Return what one reconciliation finds: the gate heads `gates` takes in, the heads of the recent pull requests
        that `known(repo, head)` does not hold, each once however many pull requests carry it, whose commit is fresh, up
        to `PER_PASS` of them, then the plant branch heads that `PlantPushes` takes in. A commit time is kept while its
        head stays unknown and listed."""
        asking, unlisted = gates(reader, now_ms, served, known)
        pulls, lines = _listed(reader, served)
        unknown: dict[tuple[str, str], HeadEvent] = {}
        for event in reconcile(recent(pulls, now_ms), known):
            unknown.setdefault((event.repo, event.head), event)
        self.commits = {head: at for head, at in self.commits.items() if head in unknown}
        taken: list[HeadEvent] = []
        for head, event in unknown.items():
            try:
                committed_ms = self._committed_ms(reader, head)
            except OSError as error:
                lines.append(f"cannot read the commit {event.head} of {event.repo}: {error}")
                continue
            if fresh(committed_ms, now_ms):
                taken.append(event)
            if len(taken) == PER_PASS:
                break
        pulled = {(slug(event.repo), event.head) for event in taken}
        plants, named = self.plants.run(
            reader, now_ms, served, lambda repo, head: (slug(repo), head) in pulled or known(repo, head)
        )
        return [*asking, *taken, *plants], [*unlisted, *lines, *named]

    def _committed_ms(self, reader: Reader, head: tuple[str, str]) -> int:
        if head not in self.commits:
            self.commits[head] = int(reader.committed(*head).timestamp() * 1000)
        return self.commits[head]
