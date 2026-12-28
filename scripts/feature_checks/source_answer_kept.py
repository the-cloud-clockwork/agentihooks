"""Live check that the sources of a landed commit are read from GitHub once, again after a read that failed, and for
each commit by itself, asked of the installed judge with GitHub and the store answered from memory."""

from typing import Any
from unittest.mock import patch

from scripts.feature_checks import tests_only_close
from scripts.feature_checks.tests_only_close import CI_ONLY, COMPUTED, LANDED, SHARED

REPO = "o/r"


class Memory:
    def __init__(self) -> None:
        self.rows: dict[str, str] = {}

    def get(self, key: str) -> str | None:
        return self.rows.get(key)

    def set(self, key: str, value: str, ex: int | None = None) -> bool:
        self.rows[key] = value
        return True


def holds() -> bool:
    """Whether a second look at a landed commit asks GitHub nothing and gives the first answer, while a failed read
    is asked again and another commit is read for itself."""
    from scripts.swarm import ci_only_sources, store

    asked: list[str] = []

    def read(path: str) -> Any:
        asked.append(path)
        return tests_only_close.github(path, CI_ONLY, "")

    def failed(path: str) -> Any:
        if "/git/blobs/" in path:
            raise store.SwarmError("GitHub API: timed out")
        return tests_only_close.github(path, CI_ONLY, "")

    def computed(path: str) -> Any:
        return tests_only_close.github(path, CI_ONLY, COMPUTED)

    with patch.object(store, "shared_client", return_value=Memory()):
        unread = ci_only_sources.eligible(REPO, LANDED, failed)
        first = ci_only_sources.eligible(REPO, LANDED, read)
        reads = len(asked)
        again = ci_only_sources.eligible(REPO, LANDED, read)
        once = len(asked) == reads
        other = ci_only_sources.eligible(REPO, SHARED, computed)
    return not unread and first == again == {CI_ONLY} and once and not other
