"""The lab scheduler's reconciliation of open pull request heads no head event reached it with.

`due` and `recent` and `fresh` are the pure bounds of a reconciliation: its cadence, which listed pull requests are
candidates by how recently they were updated, and which candidate's commit is recent enough to take in. A
`Reconciliation` holds the time of its last pass and the commit dates it has already read, and its `run` method is
the one call a scheduler pass makes, with the pull request reader the scheduler holds on that pass.
"""

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol

from scripts.ci_lab.intake import reconcile
from scripts.ci_lab.webhooks import HeadEvent

CADENCE_MS = 120_000
RECENT_MS = 3_600_000
FRESH_MS = 86_400_000
PER_PASS = 4


class Reader(Protocol):
    """The pull request reader a reconciliation needs: every open pull request of a repository and the committer
    date of one of its commits."""

    def __call__(self, repo: str) -> list[Mapping[str, Any]]: ...

    def committed(self, repo: str, sha: str) -> datetime: ...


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


@dataclass
class Reconciliation:
    """The time of a lab scheduler's last reconciliation and the commit times of the heads it is weighing, by
    repository and head."""

    last_ms: int | None = None
    commits: dict[tuple[str, str], int] = field(default_factory=dict)

    def run(
        self, reader: Reader, now_ms: int, served: frozenset[str], known: Callable[[str, str], bool]
    ) -> tuple[list[HeadEvent], list[str]]:
        """Return the head events one scheduler pass takes in and the lines it prints, when a reconciliation is
        due: the heads of the recent pull requests that `known(repo, head)` does not hold, each once however many
        pull requests carry it, whose commit is fresh, up to `PER_PASS` of them. A commit time is kept while its
        head stays unknown and listed."""
        if not due(self.last_ms, now_ms):
            return [], []
        self.last_ms = now_ms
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
        return taken, lines

    def _committed_ms(self, reader: Reader, head: tuple[str, str]) -> int:
        if head not in self.commits:
            self.commits[head] = int(reader.committed(*head).timestamp() * 1000)
        return self.commits[head]
