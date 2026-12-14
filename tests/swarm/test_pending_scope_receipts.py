from typing import Any
from unittest.mock import Mock

import pytest

from scripts.swarm import delivery_scope
from scripts.swarm_ledger import ledger_tasks


@pytest.mark.feature("deliver-pending-scope-on-settle")
@pytest.mark.parametrize("release", [{}, {"id": "one", "address": "engineer@one", "text": "scope"}])
def test_release_receipts_are_valid_task_fields_and_compare_guards(release: dict[str, str]) -> None:
    delivery_scope.check_pending_comments({"pending_release": release})
    delivery_scope.check_pending_guards({"pending_release": release})
    assert "pending_release" in ledger_tasks.UPDATABLE
    assert "pending_release" in ledger_tasks.OBJECT_FIELDS
    assert ledger_tasks.MATCHED["pending_release"] == {}
    assert ledger_tasks._guarded({"pending_release": release}, {"if_match": {"pending_release": release}}) is False
    assert (
        ledger_tasks._guarded({"pending_release": {"id": "later"}}, {"if_match": {"pending_release": release}}) is True
    )


@pytest.mark.feature("deliver-pending-scope-on-settle")
@pytest.mark.parametrize(
    "release",
    [
        None,
        [],
        "receipt",
        {"id": "one"},
        {"id": "one", "address": "engineer@one", "text": "scope", "extra": "bad"},
        {"id": "", "address": "engineer@one", "text": "scope"},
        {"id": "one", "address": " ", "text": "scope"},
        {"id": "one", "address": "engineer@one", "text": None},
    ],
)
def test_malformed_release_receipts_are_refused_in_fields_and_guards(release: Any) -> None:
    with pytest.raises(ValueError, match="^pending_release must hold id, address and text$"):
        delivery_scope.check_pending_comments({"pending_release": release})
    with pytest.raises(ValueError, match="^if_match pending_release must hold id, address and text$"):
        delivery_scope.check_pending_guards({"pending_release": release})


@pytest.mark.feature("hold-scope-pending-pull-request-checks")
def test_held_relay_metadata_is_valid_for_settle_fields_and_guards() -> None:
    comments = {
        "c1": {
            "by": "operator",
            "text": "In scope: retry",
            "relayed_by": "master",
            "relayed_from": "master pane",
            "quote": "In scope: retry",
        }
    }
    delivery_scope.check_pending_comments({"pending_comments": comments})
    delivery_scope.check_pending_guards({"pending_comments": comments})


@pytest.mark.feature("hold-scope-pending-pull-request-checks")
@pytest.mark.parametrize("field", ["relayed_by", "relayed_from", "quote"])
def test_partial_relay_metadata_is_refused(field: str) -> None:
    comments = {"c1": {"by": "operator", "text": "In scope: retry", field: "value"}}
    with pytest.raises(ValueError, match="pending_comments"):
        delivery_scope.check_pending_comments({"pending_comments": comments})


@pytest.mark.feature("hold-scope-pending-pull-request-checks")
def test_holding_the_same_relay_twice_keeps_the_first_authorization() -> None:
    task: dict[str, Any] = {"id": "t1", "state": "pr"}
    op = {
        "op": "add",
        "thread": "tasks/t1/comments",
        "id": "c1",
        "by": "operator",
        "text": "In scope: retry",
        "relayed_by": "master",
        "relayed_from": "master pane",
        "quote": "In scope: retry",
    }
    ctx = Mock(dirty=False)
    assert delivery_scope.held_comment_op({"tasks": [task]}, op, ctx, lambda value: True) is True
    ctx.dirty = False
    assert (
        delivery_scope.held_comment_op({"tasks": [task]}, {**op, "quote": "changed"}, ctx, lambda value: True) is True
    )
    assert task["pending_comments"]["c1"]["quote"] == "In scope: retry"
    assert ctx.dirty is False
