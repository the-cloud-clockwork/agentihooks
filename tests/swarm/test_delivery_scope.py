from copy import deepcopy
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.swarm import delivery_scope as scope

pytestmark = pytest.mark.unit


@pytest.fixture
def swarm_port(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    return SimpleNamespace(trace_plan=SimpleNamespace(_authorizes=Mock(return_value=True)))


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
@pytest.mark.parametrize(
    "value",
    [
        None,
        {},
        "scope",
        [""],
        [" "],
        [1],
        [{}],
        [{"text": "scope"}],
        [{"by": "operator"}],
        [{"by": "operator", "text": " "}],
        [{"by": " ", "text": "scope"}],
        [{"by": "operator", "text": 1}],
        [{"by": "operator", "text": "scope", "quote": "scope"}],
        ["scope", {"by": "operator"}],
    ],
)
def test_pending_guards_refuse_malformed_scope(value: object) -> None:
    with pytest.raises(ValueError, match="^if_match pending_scope must list held scope pieces$"):
        scope.check_pending_guards({"pending_scope": value})
    with pytest.raises(ValueError, match="^pending_scope must list held scope pieces$"):
        scope.check_pending_scope({"pending_scope": value})


@pytest.mark.feature("hold-scope-pending-pull-request-checks")
@pytest.mark.parametrize(
    "value", [[], ["plain"], [{"by": "operator", "text": "named"}], ["plain", {"by": "operator", "text": "named"}]]
)
def test_held_scope_takes_plain_and_named_pieces(value: list[object]) -> None:
    scope.check_pending_guards({"pending_scope": value})
    scope.check_pending_scope({"pending_scope": value})
    scope.check_pending_scope({})


@pytest.mark.feature("hold-scope-pending-pull-request-checks")
def test_only_the_pieces_a_write_adds_are_signed_by_its_writer() -> None:
    named = {"by": "master", "text": "named"}
    task = {"pending_scope": ["plain", named]}
    sent = ["plain", named, "plain", named, {"by": "operator", "text": "claimed"}]
    signed = scope.signed_scope(task, {"pending_scope": sent, "awaiting": "checks"}, "engineer")
    assert signed == {
        "awaiting": "checks",
        "pending_scope": [
            "plain",
            named,
            {"by": "engineer", "text": "plain"},
            {"by": "engineer", "text": "named"},
            {"by": "engineer", "text": "claimed"},
        ],
    }
    assert task == {"pending_scope": ["plain", named]}


@pytest.mark.feature("hold-scope-pending-pull-request-checks")
@pytest.mark.parametrize("fields", [{}, {"pending_scope": []}, {"description": "new"}])
def test_a_write_without_pieces_signs_nothing(fields: dict[str, Any]) -> None:
    assert scope.signed_scope({"pending_scope": ["plain"]}, fields, "engineer") is fields


@pytest.mark.feature("hold-scope-pending-pull-request-checks")
def test_description_hold_preserves_task_and_other_fields() -> None:
    task = {"state": "pr", "description": "old", "pending_scope": ["first"]}
    fields = {"description": "second", "awaiting": "checks"}
    assert scope.held_scope(task, fields, "swarm") == {
        "description": "old",
        "awaiting": "checks",
        "pending_scope": ["first", "second"],
    }
    assert task == {"state": "pr", "description": "old", "pending_scope": ["first"]}
    assert fields == {"description": "second", "awaiting": "checks"}
    held = {"description": "", "pending_scope": ["new"]}
    assert scope.held_scope({"state": "pr"}, {"description": "new"}, "swarm") == held


@pytest.mark.feature("hold-scope-pending-pull-request-checks")
@pytest.mark.parametrize("by", ["engineer@abcdef-0002", "master@abcdef-0001", "slave@abcdef-0003"])
@pytest.mark.parametrize("sent", [[], ["first"], ["first", "more"]])
def test_only_the_swarm_settles_with_a_description_beside_the_held_list(sent: list[object], by: str) -> None:
    task = {"state": "pr", "description": "old", "pending_scope": ["first"]}
    fields = {"description": "second", "pending_scope": sent}
    held = scope.held_scope(task, fields, by)
    assert held == {"description": "old", "pending_scope": [*sent, "second"]}
    assert scope.held_scope(task, fields, "swarm") is fields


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
    assert scope.held_scope(task, fields, "swarm") is fields


CLEARED = "tasks/t1: the description cannot be cleared while its pull request is open"
ENGINEER = "engineer@abcdef-0002"
TAKEN = f"{ENGINEER} cannot take a held piece out of pending_scope: only the swarm, a master or a slave does"
NAMED = {"by": "operator", "text": "named"}


@pytest.mark.feature("hold-scope-pending-pull-request-checks")
@pytest.mark.parametrize("by", ["swarm", "master@abcdef-0001", ENGINEER])
@pytest.mark.parametrize(
    "task,fields,refusal",
    [
        ({"state": "pr", "description": "old"}, {"description": ""}, CLEARED),
        ({"state": "pr", "description": "old"}, {"description": " \n"}, CLEARED),
        ({"state": "pr"}, {"description": " "}, CLEARED),
        ({"state": "pr", "description": "old"}, {"description": "", "pending_scope": ["new"]}, CLEARED),
        ({"state": "pr", "description": "old"}, {"description": "", "pending_scope": []}, CLEARED),
        ({"state": "pr", "description": "old"}, {"description": "new", "pending_scope": []}, ""),
        ({"state": "pr", "description": "old"}, {"pending_scope": []}, ""),
        ({"state": "pr", "description": "old"}, {"description": "new"}, ""),
        ({"state": "pr", "description": "old"}, {"awaiting": "checks"}, ""),
        ({"state": "pr", "description": " "}, {"description": " "}, ""),
        ({"state": "pr"}, {"description": ""}, ""),
        ({"state": "open", "description": "old"}, {"description": ""}, ""),
    ],
)
def test_only_an_open_pull_request_keeps_its_description_from_being_cleared(
    task: dict[str, Any], fields: dict[str, Any], refusal: str, by: str
) -> None:
    assert scope.scope_refusal({"id": "t1", **task}, fields, by) == refusal


@pytest.mark.feature("hold-scope-pending-pull-request-checks")
@pytest.mark.parametrize(
    "held,sent,refusal",
    [
        (["plain", NAMED], [], TAKEN),
        (["plain", NAMED], [NAMED], TAKEN),
        (["plain", NAMED], ["plain", "named"], TAKEN),
        (["plain", "plain"], ["plain"], TAKEN),
        (["plain", NAMED], ["plain", NAMED], ""),
        (["plain", NAMED], [NAMED, "more", "plain"], ""),
        ([], ["more"], ""),
        ([], [], ""),
    ],
)
def test_only_the_swarm_a_master_and_a_slave_take_a_held_piece_out(
    held: list[object], sent: list[object], refusal: str
) -> None:
    task, fields = {"id": "t1", "state": "pr", "pending_scope": held}, {"pending_scope": sent}
    before = deepcopy((task, fields))
    assert scope.scope_refusal(task, fields, ENGINEER) == refusal
    for by in ("swarm", "master@abcdef-0001", "slave@abcdef-0003"):
        assert scope.scope_refusal(task, fields, by) == ""
    assert (task, fields) == before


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
        (("operator", "comment added", "tasks/t1"), {"id": "c1", "text": "one", "released": True}),
        (("master", "comment added", "tasks/t1"), {"id": "c2", "text": "two", "released": True}),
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
