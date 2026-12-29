"""Live check that what a landed commit changed is read from GitHub once, again after a read that failed, and for each
landing by itself, asked of the installed judge with GitHub and the store answered from memory."""

from typing import Any
from unittest.mock import patch

from scripts.feature_checks.source_answer_kept import REPO, Memory
from scripts.feature_checks.tests_only_close import TASK

LANDED, EARLIER, OTHER = "a" * 40, "b" * 40, "c" * 40
FILES = {LANDED: "docs/page.md", EARLIER: "runtime.json", OTHER: "other.json"}


def holds() -> bool:
    """Whether a second look at a landing of two commits asks GitHub nothing and names the same file, while a failed
    read is asked again and another landing is read for itself."""
    from scripts.swarm import store, tests_only_proof

    asked: list[str] = []
    failing = [True]

    def read(path: str) -> Any:
        asked.append(path)
        if failing.pop() if failing else False:
            raise store.SwarmError("GitHub API: timed out")
        if "/commits?" in path:
            return [{"sha": EARLIER, "commit": {"message": f"A first part, task {TASK}"}}]
        return {"files": [{"filename": name} for sha, name in FILES.items() if f"/commits/{sha}?" in path]}

    def judged(sha: str) -> str:
        task = {"id": TASK, "pr_url": f"https://github.com/{REPO}/commit/{sha}"}
        found = tests_only_proof.require(task, read)
        return found.path if isinstance(found, tests_only_proof.Held) else ""

    with patch.object(store, "shared_client", return_value=Memory()):
        unread = judged(LANDED)
        first = judged(LANDED)
        reads = len(asked)
        again = judged(LANDED)
        once = len(asked) == reads
        other = judged(OTHER)
    return not unread and first == again == FILES[EARLIER] and once and other == FILES[OTHER]
