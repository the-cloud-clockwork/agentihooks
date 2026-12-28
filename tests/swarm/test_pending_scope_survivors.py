from copy import deepcopy
from unittest.mock import Mock

import pytest

from scripts.swarm import delivery_scope
from scripts.swarm_ledger import ledger_core

pytestmark = pytest.mark.feature("hold-scope-pending-pull-request-checks")


@pytest.mark.feature("hold-scope-pending-pull-request-checks")
def test_missing_tasks_leaves_a_comment_unheld() -> None:
    ctx = Mock()
    authorizes = Mock(return_value=True)
    op = {"op": "add", "thread": "tasks/t1/comments", "id": "c1", "text": "In scope: retry"}
    assert delivery_scope.held_comment_op({}, op, ctx, authorizes) is False
    authorizes.assert_not_called()


@pytest.mark.feature("hold-scope-pending-pull-request-checks")
def test_missing_comment_text_passes_empty_text_to_authorization() -> None:
    doc = {"tasks": [{"id": "t1", "state": "pr"}]}
    authorizes = Mock(return_value=False)
    op = {"op": "add", "thread": "tasks/t1/comments", "id": "c1"}
    assert delivery_scope.held_comment_op(doc, op, Mock(), authorizes) is False
    authorizes.assert_called_once_with({"by": "operator", "text": ""})


@pytest.mark.feature("hold-scope-pending-pull-request-checks")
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
    ctx.record.assert_called_once_with("master", "comment added", "tasks/t1", id="second", text="two", released=True)


@pytest.mark.parametrize("operation", ["edit", "delete"])
@pytest.mark.feature("hold-scope-pending-pull-request-checks")
def test_deleted_entries_cannot_be_edited_or_deleted_again(operation: str) -> None:
    thread = [{"id": "c1", "by": "operator", "text": "", "deleted": True}]
    before = deepcopy(thread)
    ctx = Mock(at=42)
    op = {"op": operation, "id": "c1"}
    assert ledger_core._apply_entry_op(op, ctx, thread, "tasks/t1", "comment", "replacement") is False
    assert thread == before
    ctx.record.assert_not_called()
