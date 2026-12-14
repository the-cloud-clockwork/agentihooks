from copy import deepcopy
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.swarm import delivery_batching
from scripts.swarm import delivery_scope as scope

pytestmark = pytest.mark.unit


@pytest.fixture
def swarm_port(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    port = SimpleNamespace(
        trace_plan=SimpleNamespace(_authorizes=Mock(return_value=True)), delivery_batching=delivery_batching
    )
    return port


@pytest.mark.feature("hold-scope-pending-pull-request-checks")
@pytest.mark.parametrize("value", [{}, {"c1": {"by": "operator", "text": "scope"}}])
def test_pending_comments_accept_exact_author_and_text_maps(value: dict[str, Any]) -> None:
    assert scope._held_comments(value) is True
    scope.check_pending_comments({"pending_comments": value})
    scope.check_pending_guards({"pending_comments": value, "pending_scope": ["scope"]})
    scope.check_pending_guards({})
    scope.check_pending_comments({})


@pytest.mark.feature("hold-scope-pending-pull-request-checks")
@pytest.mark.parametrize(
    "value",
    [
        None,
        [],
        "map",
        {"c": None},
        {"c": {}},
        {"c": {"by": "operator"}},
        {"c": {"text": "scope"}},
        {"c": {"by": "operator", "text": "scope", "extra": True}},
        {"c": {"by": "", "text": "scope"}},
        {"c": {"by": 1, "text": "scope"}},
        {"c": {"by": "operator", "text": ""}},
        {"c": {"by": "operator", "text": 1}},
    ],
)
def test_pending_comments_refuse_malformed_maps(value: object) -> None:
    assert scope._held_comments(value) is False
    with pytest.raises(ValueError, match="^pending_comments must map comment ids to an object with by and text$"):
        scope.check_pending_comments({"pending_comments": value})
    with pytest.raises(
        ValueError, match="^if_match pending_comments must map comment ids to an object with by and text$"
    ):
        scope.check_pending_guards({"pending_comments": value})


@pytest.mark.feature("hold-scope-pending-pull-request-checks")
@pytest.mark.parametrize("value", [None, {}, "scope", [""], [" "], [1]])
def test_pending_guards_refuse_malformed_scope(value: object) -> None:
    with pytest.raises(ValueError, match="^if_match pending_scope must list held scope pieces$"):
        scope.check_pending_guards({"pending_scope": value})


@pytest.mark.feature("hold-scope-pending-pull-request-checks")
def test_description_hold_preserves_task_and_other_fields() -> None:
    task = {"state": "pr", "description": "old", "pending_scope": ["first"]}
    fields = {"description": "second", "awaiting": "checks"}
    assert scope.held_scope(task, fields) == {
        "description": "old",
        "awaiting": "checks",
        "pending_scope": ["first", "second"],
    }
    assert task == {"state": "pr", "description": "old", "pending_scope": ["first"]}
    assert fields == {"description": "second", "awaiting": "checks"}
    assert scope.held_scope({"state": "pr"}, {"description": "new"}) == {"description": "", "pending_scope": ["new"]}


@pytest.mark.feature("hold-scope-pending-pull-request-checks")
@pytest.mark.parametrize(
    "task,fields",
    [
        ({"state": "pr"}, {}),
        ({"state": "pr"}, {"description": None}),
        ({"state": "open"}, {"description": "new"}),
        ({}, {"description": "new"}),
        ({"state": "pr", "description": "same"}, {"description": "same"}),
        ({"state": "pr"}, {"description": ""}),
        ({"state": "pr"}, {"description": "settled", "pending_scope": []}),
    ],
)
def test_description_bypasses_return_the_original_fields(task: dict[str, Any], fields: dict[str, Any]) -> None:
    assert scope.held_scope(task, fields) is fields


@pytest.mark.feature("hold-scope-pending-pull-request-checks")
def test_scope_authorization_passes_the_original_author_and_text(swarm_port: SimpleNamespace) -> None:
    swarm_port.trace_plan._authorizes.return_value = "authorized"
    assert scope._authorizes_scope("operator", "In scope: retry", swarm_port.trace_plan._authorizes, {}) is True
    swarm_port.trace_plan._authorizes.assert_called_once_with({"by": "operator", "text": "In scope: retry"})
    swarm_port.trace_plan._authorizes.return_value = ""
    assert scope._authorizes_scope("engineer", "status", swarm_port.trace_plan._authorizes, {}) is False


@pytest.mark.feature("hold-scope-pending-pull-request-checks")
def test_held_comment_keeps_author_and_text_once(swarm_port: SimpleNamespace) -> None:
    task: dict[str, Any] = {"id": "t1", "state": "pr"}
    doc = {"tasks": [task]}
    op = {"op": "add", "thread": "tasks/t1/comments", "id": "c1", "text": "In scope: retry"}
    ctx = Mock(dirty=False)
    assert scope.held_comment_op(doc, op, ctx, swarm_port.trace_plan._authorizes) is True
    assert task["pending_comments"] == {"c1": {"by": "operator", "text": "In scope: retry"}}
    assert ctx.dirty is True
    swarm_port.trace_plan._authorizes.assert_called_once_with({"by": "operator", "text": "In scope: retry"})
    ctx.dirty = False
    assert (
        scope.held_comment_op(
            doc, {**op, "by": "master", "text": "replacement"}, ctx, swarm_port.trace_plan._authorizes
        )
        is True
    )
    assert ctx.dirty is False
    assert task["pending_comments"]["c1"] == {"by": "operator", "text": "In scope: retry"}
    assert (
        scope.held_comment_op(
            doc, {**op, "id": "c2", "by": "master", "text": "second"}, ctx, swarm_port.trace_plan._authorizes
        )
        is True
    )
    assert task["pending_comments"]["c2"] == {"by": "master", "text": "second"}


@pytest.mark.feature("hold-scope-pending-pull-request-checks")
@pytest.mark.parametrize(
    "changes,task,authorized",
    [
        ({"op": "update"}, {"id": "t1", "state": "pr"}, True),
        ({"thread": "phases/t1/comments"}, {"id": "t1", "state": "pr"}, True),
        ({"thread": "tasks/t1/notes"}, {"id": "t1", "state": "pr"}, True),
        ({"to": "engineer"}, {"id": "t1", "state": "pr"}, True),
        ({"notice": False}, {"id": "t1", "state": "pr"}, True),
        ({"outcome": "done"}, {"id": "t1", "state": "pr"}, True),
        ({}, {"id": "t2", "state": "pr"}, True),
        ({}, {"id": "t1", "state": "open"}, True),
        ({}, {"id": "t1", "state": "pr"}, False),
    ],
)
def test_unheld_comments_leave_the_document_untouched(
    swarm_port: SimpleNamespace,
    changes: dict[str, Any],
    task: dict[str, Any],
    authorized: bool,
) -> None:
    swarm_port.trace_plan._authorizes.return_value = authorized
    doc = {"tasks": [task]}
    before = deepcopy(doc)
    ctx = Mock(dirty=False)
    op = {"op": "add", "thread": "tasks/t1/comments", "id": "c1", "text": "scope", **changes}
    assert scope.held_comment_op(doc, op, ctx, swarm_port.trace_plan._authorizes) is False
    assert doc == before
    assert ctx.dirty is False


@pytest.mark.feature("hold-scope-pending-pull-request-checks")
def test_flush_preserves_comment_order_authors_timestamps_and_records_once() -> None:
    task: dict[str, Any] = {
        "id": "t1",
        "pending_comments": {
            "c1": {"by": "operator", "text": "one"},
            "c2": {"by": "master", "text": "two"},
        },
    }
    ctx = Mock(at=42)
    scope.flush_pending_comments(task, {"pending_comments": {}}, ctx)
    assert task["comments"] == [
        {"id": "c1", "by": "operator", "at": 42, "text": "one"},
        {"id": "c2", "by": "master", "at": 42, "text": "two"},
    ]
    assert ctx.record.call_args_list == [
        (("operator", "comment added", "tasks/t1"), {"id": "c1", "text": "one"}),
        (("master", "comment added", "tasks/t1"), {"id": "c2", "text": "two"}),
    ]
    ctx.record.reset_mock()
    scope.flush_pending_comments(task, {"pending_comments": {}}, ctx)
    assert len(task["comments"]) == 2
    ctx.record.assert_not_called()


@pytest.mark.feature("hold-scope-pending-pull-request-checks")
@pytest.mark.parametrize(
    "task,fields",
    [
        ({"id": "t1"}, {"pending_comments": {}}),
        ({"id": "t1", "pending_comments": {}}, {"pending_comments": {}}),
        ({"id": "t1", "pending_comments": {"c": {"by": "operator", "text": "scope"}}}, {}),
        ({"id": "t1", "pending_comments": {"c": {"by": "operator", "text": "scope"}}}, {"pending_comments": {"c": {}}}),
    ],
)
def test_flush_requires_a_settle_clearing_an_existing_batch(task: dict[str, Any], fields: dict[str, Any]) -> None:
    before = deepcopy(task)
    ctx = Mock()
    scope.flush_pending_comments(task, fields, ctx)
    assert task == before
    ctx.record.assert_not_called()


@pytest.mark.feature("fold-scope-in-flight")
@pytest.mark.parametrize("state", ["claimed", "pr"])
def test_fold_refusal_names_the_related_inflight_target(swarm_port: SimpleNamespace, state: str) -> None:
    task = {"id": "new", "phase": "p1", "doc_items": ["item"]}
    target = {"id": "held", "state": state, "phase": "p1", "doc_items": ["item"]}
    assert scope.fold_refusal(task, [target]) == delivery_batching.fold_message("task new", "held", state, "a new task")


@pytest.mark.feature("fold-scope-in-flight")
@pytest.mark.parametrize("fields", [{"lane": "review"}, {"lane": "plan"}, {"covers_job": "failed"}, {"critical": True}])
def test_fold_refusal_preserves_delivery_exceptions(swarm_port: SimpleNamespace, fields: dict[str, Any]) -> None:
    task = {"id": "new", "phase": "p1", "doc_items": ["item"], **fields}
    target = {"id": "held", "state": "pr", "phase": "p1", "doc_items": ["item"]}
    assert scope.fold_refusal(task, [target]) == ""


@pytest.mark.feature("fold-scope-in-flight")
def test_fold_refusal_leaves_unrelated_work_unheld(swarm_port: SimpleNamespace) -> None:
    assert scope.fold_refusal({"id": "new"}, []) == ""
