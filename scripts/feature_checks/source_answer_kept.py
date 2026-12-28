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
    from scripts.swarm import ci_only_sources, merge_queue, store

    asked: list[str] = []
    packed = {LANDED: "", SHARED: COMPUTED}
    failing = [True]

    def read(path: str) -> Any:
        asked.append(path)
        return tests_only_close.github(path, CI_ONLY, "")

    def download(reader: Any, path: str, *, deadline: Any) -> bytes:
        asked.append(path)
        if failing.pop() if failing else False:
            raise store.SwarmError("GitHub API: timed out")
        return tests_only_close.archive(tests_only_close.sources(packed[path.rpartition("/")[2]]))

    def judged(sha: str) -> set[str]:
        try:
            found = ci_only_sources.place(REPO, sha, {CI_ONLY}, read)
        except store.SwarmError:
            return set()
        return set() if isinstance(found, ci_only_sources.Held) else set(found)

    with (
        patch.object(store, "shared_client", return_value=Memory()),
        patch.object(merge_queue.GitHubSourceControl, "download", download),
    ):
        unread = judged(LANDED)
        first = judged(LANDED)
        reads = len(asked)
        again = judged(LANDED)
        once = len(asked) == reads
        other = judged(SHARED)
    return not unread and first == again == {CI_ONLY} and once and not other
