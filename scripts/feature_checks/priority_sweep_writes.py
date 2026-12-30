"""Live check that the installed priorities sweep clears 250 stale priorities in writes the ledger takes."""

from typing import Any
from unittest.mock import Mock, patch

COUNT = 250


def _store() -> Mock:
    store = Mock()
    store.redis.get.return_value = None
    return store


def every_one_cleared() -> bool:
    from jsonschema import Draft202012Validator

    from scripts.swarm import ledger_events, priority_sweep
    from scripts.swarm.ledger_client import LedgerClient
    from scripts.swarm_ledger.api import schemas

    accepted: Any = Draft202012Validator(schemas.MUTATION)
    cleared: list[str] = []

    class Ledger(LedgerClient):
        def _call(self, slug: str, ops: list[dict[str, Any]] | None = None) -> dict[str, Any]:
            if ops and accepted.is_valid({"operation_id": "probe", "ops": ops, "guards": {}}):
                cleared.extend(op["target"] for op in ops)
            return {}

    ids = [str(n) for n in range(COUNT)]
    doc: dict[str, Any] = {
        "tasks": [{"id": n, "done": True} for n in ids],
        "priorities": [{"id": n, "item": f"tasks/{n}"} for n in ids],
    }
    with patch.object(ledger_events, "new_events", return_value=[]):
        priority_sweep.priority_pass(_store(), "probe", doc, Ledger(), judge=Mock(), github=Mock())
    return cleared == ids


def goes_past_a_refusal() -> bool:
    """Whether a sweep whose first clear the ledger refuses still sends the later ones and tells only those cleared."""
    from scripts.swarm import ledger_client, ledger_events, priority_sweep

    asked: list[str] = []

    class Ledger(ledger_client.LedgerClient):
        def _call(self, slug: str, ops: list[dict[str, Any]] | None = None) -> dict[str, Any]:
            asked.extend(op["target"] for op in ops or [])
            if ops and ops[0]["target"] == "0":
                refused = ledger_client.LedgerRefused("the made up ledger refuses entry 0")
                refused.rejected = [ops[0]["id"]]
                raise refused
            return {}

    ids = [str(n) for n in range(COUNT)]
    doc: dict[str, Any] = {
        "tasks": [{"id": n, "done": True} for n in ids],
        "priorities": [{"id": n, "item": f"tasks/{n}"} for n in ids],
    }
    with patch.object(ledger_events, "new_events", return_value=[]):
        told = priority_sweep.priority_pass(_store(), "probe", doc, Ledger(), judge=Mock(), github=Mock())
    return asked == ids and told == [f"cleared the priority on tasks/{n}: its item is done" for n in ids[1:]]
