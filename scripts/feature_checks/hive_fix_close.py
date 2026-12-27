"""Live check that a marked fix closed from a hive, whose login may not write the list of pending checks, waits for its fresh
session check, which the merge pass registers, whether it landed by a commit or by a merged pull request, asked of the
installed close and merge pass over one task held in memory."""

from typing import Any
from unittest.mock import MagicMock, patch

SLUG = "probe"
AGENT = "engineer@abcdef-0001"
COMMIT = f"https://github.com/o/r/commit/{'a' * 40}"
PULL = "https://github.com/o/r/pull/9"


def waits() -> bool:
    """Whether a landing by a commit and by a merged pull request waits, and an open pull request does not."""
    return _registered("code", COMMIT) and _registered("troubleshoot", PULL) and not _left("troubleshoot", PULL, "OPEN")


def _registered(kind: str, link: str) -> bool:
    """Whether the merge pass registers the check of the task left to it and closes nothing without a receipt."""
    from scripts.swarm import fresh_proof, ready

    row = _left(kind, link, "MERGED")
    ledger, hub = MagicMock(), MagicMock()
    with (
        patch.object(fresh_proof, "_unloaded", return_value=False),
        patch.object(fresh_proof, "_read", return_value={"files": [{"filename": "scripts/product.py"}]}),
        patch.object(fresh_proof, "passed", return_value=False),
    ):
        ready.merge_pass(ready.Pass(hub, SLUG, ledger, MagicMock(), MagicMock(), 1), {SLUG: dict(row)})
    registered = [call.args[:2] for call in hub.redis.hset.call_args_list]
    left = (row.get("state"), row.get("claimed_by"), row.get("awaiting")) == ("open", "", fresh_proof.FRESH)
    kept = left and row["pr_url"] == link and not ledger.update_task.called
    return kept and registered == [(fresh_proof.PENDING, fresh_proof.field_key(SLUG, SLUG))]


def _left(kind: str, link: str, state: str) -> dict[str, Any]:
    """The task as a close by ``link`` whose write of the list is refused leaves it, empty when it keeps its agent."""
    from scripts.storage.errors import NotPermitted
    from scripts.swarm import fresh_proof, ledger_events, ready
    from scripts.swarm import store as stores
    from scripts.swarm.store import SwarmError
    from scripts.swarm_ledger import ledger_tasks

    row: dict[str, Any] = {"id": SLUG, "kind": kind, "change": "fix", fresh_proof.FIELD: "fresh-receipt-rule"}
    row.update(state="claimed", claimed_by=AGENT, pr_url=link)
    ledger, hive = MagicMock(), MagicMock()
    hive.redis.hset.side_effect = NotPermitted("permissions violation")

    def update_task(slug: str, task_id: str, fields: dict[str, Any], **guards: Any) -> dict[str, Any]:
        row.update(fields)
        return dict(row)

    ledger.update_task.side_effect = update_task
    with (
        patch.object(fresh_proof, "_unloaded", return_value=False),
        patch.object(fresh_proof, "_read", return_value={"files": [{"filename": "scripts/product.py"}]}),
        patch.object(fresh_proof, "passed", return_value=False),
        patch.object(stores, "connect", return_value=hive),
        patch.object(ledger_events, "view", return_value=ledger_events.PullRequest(state, 1, 1, False)),
    ):
        refusal = ledger_tasks.fresh_refusal(SLUG, {**row, "state": "done"})
        waiting = ready.wait_fresh(ledger, SLUG, dict(row), {"pr_url": link}, AGENT, SwarmError(refusal))
    return row if waiting else {}
