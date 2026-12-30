"""Live check that a fix landed on dev with no check name leaves its agent, has the slave seat asked for the name once
and closes on the named check, asked of the installed close and merge pass over one task held in memory."""

from typing import Any
from unittest.mock import MagicMock, patch

SLUG = "probe"
AGENT = "engineer@abcdef-0001"
COMMIT = f"https://github.com/o/r/commit/{'a' * 40}"
CHECK = "fresh-receipt-rule"
FILES = ("scripts/product.py", f"scripts/feature_checks/registered/{CHECK.replace('-', '_')}.py")


def waits() -> bool:
    """Whether the refusal of a landing with no check name frees the seat, the merge pass asks for the name once with
    the check the landing registered, closes nothing without it, and closes on the receipt of the named check."""
    from scripts.swarm import fresh_proof, ledger_events, linked_issues, name_wait, ready
    from scripts.swarm.store import SwarmError

    row: dict[str, Any] = {"id": SLUG, "change": "fix", "repairs": "a cause", "state": "claimed", "claimed_by": AGENT}
    ledger, store, mail = MagicMock(), MagicMock(), MagicMock(master=f"master@{SLUG}")
    kept: dict[str, str] = {}

    def update_task(slug: str, task_id: str, fields: dict[str, Any], **guards: Any) -> dict[str, Any]:
        row.update(fields)
        return dict(row)

    def key(*parts: str) -> str:
        return ":".join(parts)

    def write(name: str, value: str, ex: int = 0) -> None:
        kept[name] = value

    def read(path: str) -> Any:
        return {"files": [{"filename": name} for name in FILES]} if f"/commits/{'a' * 40}" in path else []

    def turn(shown: bool = False) -> None:
        with patch.object(fresh_proof, "passed", return_value=shown):
            ready.merge_pass(ready.Pass(store, SLUG, ledger, MagicMock(), MagicMock(), 1), {SLUG: dict(row)})

    ledger.update_task.side_effect = update_task
    store.key.side_effect, store.redis.get.side_effect, store.redis.set.side_effect = key, kept.get, write
    with (
        patch.object(fresh_proof, "_unloaded", return_value=False),
        patch.object(fresh_proof, "_read", side_effect=read),
        patch.object(linked_issues, "settle", return_value=[]),
        patch.object(ledger_events, "Mail", return_value=mail),
        patch.object(name_wait, "InboxStore"),
    ):
        with patch.object(fresh_proof, "passed", return_value=False):
            refused = fresh_proof.require(store.redis, SLUG, {**row, "pr_url": COMMIT})
        ready.wait_fresh(ledger, SLUG, dict(row), {"pr_url": COMMIT}, AGENT, SwarmError(refused))
        left = (row["state"], row["claimed_by"], row.get("awaiting")) == ("open", "", fresh_proof.FRESH)
        turn()
        turn()
        sent = [call.args[1:] for call in mail.inbox.send.call_args_list]
        asked = len(sent) == 1 and sent[0][0] == f"slave@{SLUG}" and f"registered {CHECK}." in sent[0][1]
        row[fresh_proof.FIELD] = CHECK
        turn()
        waiting = left and row["state"] == "open"
        turn(shown=True)
    return waiting and asked and row["state"] == "done"
