"""Live check that a marked fix landed straight on dev waits for its fresh session check with no agent and closes on its
receipt, asked of the installed close and merge pass over one task held in memory."""

from typing import Any
from unittest.mock import MagicMock, patch

SLUG = "probe"
AGENT = "engineer@abcdef-0001"
COMMIT = f"https://github.com/o/r/commit/{'a' * 40}"


def alone() -> bool:
    """Whether the task is released to the wait only by the refusal that registered its check, stays there without a
    receipt and closes with one."""
    from scripts.swarm import fresh_proof, linked_issues, ready
    from scripts.swarm.store import SwarmError

    row: dict[str, Any] = {"id": SLUG, "change": "fix", fresh_proof.FIELD: "fresh-receipt-rule", "pr_url": COMMIT}
    row.update(state="claimed", claimed_by=AGENT)
    ledger, store = MagicMock(), MagicMock()

    def update_task(slug: str, task_id: str, fields: dict[str, Any], **guards: Any) -> dict[str, Any]:
        row.update(fields)
        return dict(row)

    def left(refusal: str) -> bool:
        ready.wait_fresh(ledger, SLUG, dict(row), {"pr_url": COMMIT}, AGENT, SwarmError(refusal))
        return (row["state"], row["claimed_by"], row.get("awaiting")) == ("open", "", fresh_proof.FRESH)

    def closed(shown: bool) -> bool:
        with patch.object(fresh_proof, "passed", return_value=shown):
            ready.merge_pass(ready.Pass(store, SLUG, ledger, MagicMock(), MagicMock(), 1), {SLUG: dict(row)})
        return row["state"] == "done"

    ledger.update_task.side_effect = update_task
    with (
        patch.object(fresh_proof, "_unloaded", return_value=False),
        patch.object(fresh_proof, "_read", return_value={"files": [{"filename": "scripts/product.py"}]}),
        patch.object(linked_issues, "settle", return_value=[]),
    ):
        with patch.object(fresh_proof, "passed", return_value=False):
            waits = fresh_proof.require(store.redis, SLUG, dict(row))
        kept = not left("a fix closes only on a registered fresh session check")
        return kept and left(waits) and not closed(False) and closed(True)
