from copy import deepcopy
from typing import Any
from unittest.mock import Mock, patch

import pytest

from scripts.swarm import delivery_scope
from scripts.swarm_ledger import ledger_relay

pytestmark = pytest.mark.feature("hold-scope-pending-pull-request-checks")


def relay_op() -> dict[str, Any]:
    return {
        "op": "relay",
        "id": "scope-one",
        "by": "master@one",
        "item": "tasks/t1",
        "text": "In scope: retry failed sends",
        "quote": "In scope: retry failed sends",
    }


@pytest.mark.feature("hold-scope-pending-pull-request-checks")
@pytest.mark.parametrize("text", ["In scope: retry failed sends", "Retry failed sends"])
def test_verified_relay_is_held_and_flushes_its_authorization_metadata(text: str) -> None:
    task: dict[str, Any] = {"id": "t1", "state": "pr", "description": "original", "comments": []}
    ctx = Mock(at=42)
    op = {**relay_op(), "text": text, "quote": text}
    with patch.object(ledger_relay, "orchestrator_words", return_value=op["quote"]):
        assert ledger_relay.apply({"tasks": [task]}, op, ctx) is True
    assert task["comments"] == []
    assert task["description"] == "original"
    marks = ledger_relay.marks_of(op, {"quote": op["quote"]})
    assert task["pending_comments"] == {op["id"]: {"by": "operator", "text": op["text"], **marks}}
    ctx.record.assert_not_called()
    delivery_scope.flush_pending_comments(task, {"pending_comments": {}}, ctx)
    assert task["comments"] == [{"id": op["id"], "by": "operator", "at": 42, "text": op["text"], **marks}]
    ctx.record.assert_called_once_with(
        "operator", "comment added", "tasks/t1", id=op["id"], text=op["text"], **marks, released=True
    )


@pytest.mark.feature("hold-scope-pending-pull-request-checks")
def test_unverified_relay_changes_neither_active_nor_pending_scope() -> None:
    task = {"id": "t1", "state": "pr", "description": "original", "comments": []}
    before = deepcopy(task)
    ctx = Mock(at=42)
    with patch.object(ledger_relay, "orchestrator_words", return_value=""):
        assert ledger_relay.apply({"tasks": [task]}, relay_op(), ctx) is False
    assert task == before
    ctx.record.assert_not_called()
