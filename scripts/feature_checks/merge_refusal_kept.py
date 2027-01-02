"""Live check that the installed merge pass asks the ledger again to close a fix it refused for a check its build lacks
only once the task or the running build changed, over one task held in memory."""

from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from scripts.feature_checks.landing_question_bounded import Store

CHECK = "fresh-receipt-rule"


def kept() -> bool:
    """Whether two equal passes make one close call, and a changed task and a changed build one more each."""
    from scripts.swarm import fresh_proof, naming, ready
    from scripts.swarm.ledger_client import LedgerRefused

    memory = Store()
    slug = naming.build("engineer", "abc123", 1)
    closes: list[str] = []
    row: dict[str, Any] = {"id": "probe", "state": "open", "awaiting": fresh_proof.FRESH, fresh_proof.FIELD: CHECK}
    row["pr_url"] = f"https://github.com/{fresh_proof.PACKAGE}/commit/{'a' * 40}"

    def update_task(slug: str, task_id: str, fields: dict[str, Any], **guards: Any) -> dict[str, Any]:
        closes.append(task_id)
        raise LedgerRefused(f"a fix {fresh_proof.NAMELESS}: {CHECK} {fresh_proof.UNBUILT}")

    ledger = SimpleNamespace(update_task=update_task)

    def unread(url: str) -> None:
        return None

    def asked(*names: str) -> int:
        """The close calls two passes make under a build that serves these checks."""
        before = len(closes)
        with patch.object(fresh_proof, "served", return_value=frozenset(names)):
            for _ in range(2):
                ready.merge_pass(ready.Pass(memory, slug, ledger, unread, unread, 1), {"probe": dict(row)})
        return len(closes) - before

    with patch.object(fresh_proof, "passed", return_value=True):
        first = asked("old")
        row["title"] = "changed"
        return (first, asked("old"), asked("old", "new")) == (1, 1, 1)
