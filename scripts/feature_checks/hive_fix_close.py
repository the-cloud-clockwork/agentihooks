"""Live check that a marked fix closed from a hive, whose login may not write the list of pending checks, waits for its fresh
session check, which the merge pass registers, asked of the installed close and merge pass over one task held in memory."""

from typing import Any
from unittest.mock import MagicMock, patch

SLUG = "probe"
AGENT = "engineer@abcdef-0001"
COMMIT = f"https://github.com/o/r/commit/{'a' * 40}"


def waits() -> bool:
    """Whether the refused write leaves the task to its check with no agent, and the merge pass registers that check and
    closes nothing without a receipt."""
    from scripts.storage.errors import NotPermitted
    from scripts.swarm import fresh_proof, ready
    from scripts.swarm import store as stores
    from scripts.swarm.store import SwarmError
    from scripts.swarm_ledger import ledger_tasks

    row: dict[str, Any] = {"id": SLUG, "change": "fix", fresh_proof.FIELD: "fresh-receipt-rule", "pr_url": COMMIT}
    row.update(state="claimed", claimed_by=AGENT)
    ledger, hive, hub = MagicMock(), MagicMock(), MagicMock()
    hive.redis.hset.side_effect = NotPermitted("permissions violation")

    def update_task(slug: str, task_id: str, fields: dict[str, Any], **guards: Any) -> dict[str, Any]:
        row.update(fields)
        return dict(row)

    ledger.update_task.side_effect = update_task
    with (
        patch.object(fresh_proof, "_unloaded", return_value=False),
        patch.object(fresh_proof, "passed", return_value=False),
        patch.object(stores, "connect", return_value=hive),
    ):
        refusal = ledger_tasks.fresh_refusal(SLUG, {**row, "state": "done"})
        if not ready.wait_fresh(ledger, SLUG, dict(row), {"pr_url": COMMIT}, AGENT, SwarmError(refusal)):
            return False
        ready.merge_pass(ready.Pass(hub, SLUG, ledger, MagicMock(), MagicMock(), 1), {SLUG: dict(row)})
    registered = [call.args[:2] for call in hub.redis.hset.call_args_list]
    left = (row["state"], row["claimed_by"], row["awaiting"]) == ("open", "", fresh_proof.FRESH)
    return left and registered == [(fresh_proof.PENDING, fresh_proof.field_key(SLUG, SLUG))]
