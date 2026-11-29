"""The lab scheduler's reconciliation of open pull request heads no head event reached it with.

`due` and `recent` and `fresh` are the pure bounds of a reconciliation: its cadence, which listed pull requests are
candidates by how recently they were updated, and which candidate's commit is recent enough to take in. A
`Reconciliation` holds the pull request reader, the time of its last pass and the commit dates it has already read,
and its `run` method is the one call a scheduler pass makes.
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


def _commit_ms(reader: Reader, repo: str, head: str) -> int:
    return int(reader.committed(repo, head).timestamp() * 1000)


@dataclass
class Reconciliation:
    """The pull request reader of a lab scheduler, the time of its last pass and the commit dates it has read."""

    reader: Reader
    last_ms: int | None = None
    commits: dict[str, int] = field(default_factory=dict)

    def run(
        self, now_ms: int, served: frozenset[str], known: Callable[[str, str], bool]
    ) -> tuple[list[HeadEvent], list[str]]:
        """Return the reconciled head events and the lines to print of one scheduler pass, when one is due."""
        if not due(self.last_ms, now_ms):
            return [], []
        self.last_ms = now_ms
        pulls: list[Mapping[str, Any]] = []
        lines: list[str] = []
        for repo in sorted(served):
            try:
                pulls.extend(self.reader(repo))
            except OSError as error:
                lines.append(f"cannot list the open pull requests of {repo}: {error}")
        selected = self._selected(recent(pulls, now_ms), now_ms, known, lines)
        return reconcile(selected, lambda repo, head: False), lines

    def _selected(
        self,
        candidates: list[Mapping[str, Any]],
        now_ms: int,
        known: Callable[[str, str], bool],
        lines: list[str],
    ) -> list[Mapping[str, Any]]:
        selected: list[Mapping[str, Any]] = []
        for pull in candidates:
            repo, head = pull["base"]["repo"]["html_url"], pull["head"]["sha"]
            if known(repo, head) or not self._fresh(repo, head, now_ms, lines):
                continue
            selected.append(pull)
            if len(selected) == PER_PASS:
                break
        return selected

    def _fresh(self, repo: str, head: str, now_ms: int, lines: list[str]) -> bool:
        committed_ms = self.commits.get(head)
        if committed_ms is None:
            try:
                committed_ms = _commit_ms(self.reader, repo, head)
            except OSError as error:
                lines.append(f"cannot read the commit {head} of {repo}: {error}")
                return False
            self.commits[head] = committed_ms
        return fresh(committed_ms, now_ms)
