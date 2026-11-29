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
    return False


def recent(pulls: Iterable[Mapping[str, Any]], now_ms: int) -> list[Mapping[str, Any]]:
    """Return the listed pull requests updated within `RECENT_MS` of `now_ms`, most recently updated first."""
    return []


def fresh(committed_ms: int, now_ms: int) -> bool:
    """Whether a commit committed at `committed_ms` is within `FRESH_MS` of `now_ms`."""
    return False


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
        return [], []
