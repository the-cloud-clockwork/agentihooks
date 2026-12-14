from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from scripts.swarm import delivery_batching, delivery_scope
from scripts.swarm_ledger import ledger_core, ledger_splits

pytestmark = pytest.mark.feature("fold-scope-in-flight")


@pytest.mark.parametrize("kind", ["review", "plan"])
@pytest.mark.feature("fold-scope-in-flight")
def test_exemption_uses_kind_even_in_the_engineering_lane(kind: str) -> None:
    assert delivery_batching.exempt({"lane": "eng", "kind": kind}) is True


@pytest.mark.feature("fold-scope-in-flight")
def test_closed_subject_has_no_fold_target() -> None:
    task = {"id": "closed", "state": "done", "phase": "p1", "territory": ["same"]}
    rows = {"closed": task, "active": {"id": "active", "state": "claimed", "phase": "p1", "territory": ["same"]}}
    assert delivery_batching.fold_target(task, rows) == ""


@pytest.mark.parametrize("state", ["claimed", "pr"])
@pytest.mark.feature("fold-scope-in-flight")
def test_split_refusal_uses_the_related_target_and_exact_message(state: str) -> None:
    task = {"id": "subject", "kind": "code", "phase": "p1", "territory": ["same"]}
    other = {"id": "active", "state": state, "phase": "p1", "territory": ["same"]}
    rows = [{"id": "unrelated", "state": "open", "territory": ["elsewhere"]}, task, other]
    with patch.object(ledger_splits.ports, "swarm", return_value=SimpleNamespace(delivery_batching=delivery_batching)):
        assert ledger_splits.fold_refusal("tasks/subject", task, rows) == (
            f"tasks/subject is related to tasks/active, which is {state}: add this scope to tasks/active "
            "with an in scope comment instead of a split"
        )


@pytest.mark.feature("fold-scope-in-flight")
def test_split_application_refuses_without_changing_the_task() -> None:
    task = {"id": "subject", "kind": "code", "phase": "p1", "territory": ["same"]}
    doc = {"tasks": [task, {"id": "active", "state": "claimed", "phase": "p1", "territory": ["same"]}]}
    before = deepcopy(doc)
    ctx = Mock(refused=[])
    port = SimpleNamespace(delivery_batching=delivery_batching, naming=SimpleNamespace(lane_of=lambda by: "master"))
    op = {"by": "master", "item": "tasks/subject", "halves": ["first", "second"]}
    with patch.object(ledger_splits.ports, "swarm", return_value=port):
        assert ledger_splits.apply(doc, op, ctx) is False
    assert ctx.refused == [
        "tasks/subject is related to tasks/active, which is claimed: add this scope to tasks/active "
        "with an in scope comment instead of a split"
    ]
    assert doc == before
    ctx.stamp.assert_not_called()
    ctx.record.assert_not_called()


@pytest.mark.feature("fold-scope-in-flight")
def test_missing_tasks_leaves_a_comment_unheld() -> None:
    ctx = Mock()
    authorizes = Mock(return_value=True)
    op = {"op": "add", "thread": "tasks/t1/comments", "id": "c1", "text": "In scope: retry"}
    assert delivery_scope.held_comment_op({}, op, ctx, authorizes) is False
    authorizes.assert_not_called()


@pytest.mark.feature("fold-scope-in-flight")
def test_missing_comment_text_passes_empty_text_to_authorization() -> None:
    doc = {"tasks": [{"id": "t1", "state": "pr"}]}
    authorizes = Mock(return_value=False)
    op = {"op": "add", "thread": "tasks/t1/comments", "id": "c1"}
    assert delivery_scope.held_comment_op(doc, op, Mock(), authorizes) is False
    authorizes.assert_called_once_with({"by": "operator", "text": ""})


@pytest.mark.feature("fold-scope-in-flight")
def test_duplicate_held_comment_does_not_skip_the_next_comment() -> None:
    existing = {"id": "first", "by": "operator", "at": 1, "text": "one"}
    task = {
        "id": "t1",
        "comments": [existing],
        "pending_comments": {"first": {"by": "operator", "text": "one"}, "second": {"by": "master", "text": "two"}},
    }
    ctx = Mock(at=42)
    delivery_scope.flush_pending_comments(task, {"pending_comments": {}}, ctx)
    assert task["comments"] == [existing, {"id": "second", "by": "master", "at": 42, "text": "two"}]
    ctx.record.assert_called_once_with("master", "comment added", "tasks/t1", id="second", text="two")


@pytest.mark.parametrize("operation", ["edit", "delete"])
@pytest.mark.feature("fold-scope-in-flight")
def test_deleted_entries_cannot_be_edited_or_deleted_again(operation: str) -> None:
    thread = [{"id": "c1", "by": "operator", "text": "", "deleted": True}]
    before = deepcopy(thread)
    ctx = Mock(at=42)
    op = {"op": operation, "id": "c1"}
    assert ledger_core._apply_entry_op(op, ctx, thread, "tasks/t1", "comment", "replacement") is False
    assert thread == before
    ctx.record.assert_not_called()
