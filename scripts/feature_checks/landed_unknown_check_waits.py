from typing import Any
from unittest.mock import MagicMock, patch

from scripts.swarm import fresh_proof, ledger_events, naming, ready, store
from scripts.swarm.store import SwarmError


def holds() -> bool:
    name = "newer-than-the-service"
    commit = f"https://github.com/o/r/commit/{'a' * 40}"
    agent = naming.build("engineer", "a1b2c3", 1)
    row: dict[str, Any] = {
        "id": "t1",
        "kind": "code",
        "change": "fix",
        "fresh_check": name,
        "state": "claimed",
        "claimed_by": agent,
        "pr_url": commit,
    }
    ledger, redis = MagicMock(), MagicMock()

    def read(path: str) -> Any:
        if "/commits?" in path:
            return []
        return {
            "files": [
                {"filename": "scripts/product.json", "status": "modified"},
                {"filename": "scripts/feature_checks/registered/newer_than_the_service.py", "status": "added"},
            ]
        }

    def update(slug: str, task_id: str, fields: dict[str, Any], **guards: Any) -> dict[str, Any]:
        row.update(fields)
        return dict(row)

    ledger.update_task.side_effect = update
    with (
        patch.object(fresh_proof, "_unloaded", return_value=False),
        patch.object(fresh_proof, "served", return_value=frozenset()),
        patch.object(fresh_proof, "_read", side_effect=read),
        patch.object(ledger_events, "landed", return_value="fix task t1"),
        patch.object(store, "connect", return_value=MagicMock(redis=redis)),
        patch.object(fresh_proof, "passed", return_value=False) as receipt,
    ):
        with fresh_proof.landings_kept(fresh_proof.ask_landings("probe", [row])):
            waiting = fresh_proof.require(redis, "probe", row, landing=fresh_proof.kept_landing)
        if fresh_proof.WAITS.format(check=name) not in waiting:
            return False
        refused = SwarmError(f"a fix {fresh_proof.NAMELESS}")
        if not ready.wait_fresh(ledger, "probe", dict(row), {"pr_url": commit}, agent, refused):
            return False
        if (row["state"], row["claimed_by"], row.get("awaiting")) != ("open", "", fresh_proof.FRESH):
            return False
        with fresh_proof.landings_kept(fresh_proof.ask_landings("probe", [row])):
            if not fresh_proof.require(redis, "probe", row, landing=fresh_proof.kept_landing):
                return False
            receipt.return_value = True
            if fresh_proof.require(redis, "probe", row, landing=fresh_proof.kept_landing):
                return False
        unknown = {**row, "fresh_check": "registered-nowhere"}
        with fresh_proof.landings_kept(fresh_proof.ask_landings("probe", [unknown])):
            return fresh_proof.NAMELESS in fresh_proof.require(
                redis, "probe", unknown, landing=fresh_proof.kept_landing
            )
