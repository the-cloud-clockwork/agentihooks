from collections.abc import Callable
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock
from uuid import uuid4

import pytest

from hooks.context import operator_words
from scripts.swarm import trace_plan
from scripts.swarm_ledger import ledger_core as core
from scripts.tick.steps import pending_scope
from tests.swarm_ledger.test_task_split import ENGINEER, MASTER, SLUG, ledger_dir, row, update  # noqa: F401

pytestmark = pytest.mark.unit

URL = "https://github.com/o/r/pull/9"
SLAVE = "slave@abcdef-0003"


def claim_in_pr(task_id: str = "t1") -> None:
    update(task_id, {"state": "pr", "claimed_by": ENGINEER, "pr_url": URL})


def comment(task_id: str, text: str, entry_id: str, by: str | None = None) -> tuple[dict[str, Any], list[str]]:
    op: dict[str, Any] = {"op": "add", "id": entry_id, "thread": f"tasks/{task_id}/comments", "text": text}
    if by is not None:
        op["by"] = by
    return core.sync(SLUG, ops=[op])


def settle(task_id: str, description: str, if_match: dict[str, Any] | None = None) -> tuple[dict[str, Any], list[str]]:
    op: dict[str, Any] = {
        "op": "task_update",
        "id": f"settle-{task_id}",
        "by": "swarm",
        "item": f"tasks/{task_id}",
        "fields": {"description": description, "pending_scope": [], "pending_comments": {}},
    }
    if if_match is not None:
        op["if_match"] = if_match
    return core.sync(SLUG, ops=[op])


@pytest.mark.feature("hold-scope-pending-pull-request-checks")
def test_a_description_change_on_a_pr_task_is_held_as_pending_scope() -> None:
    claim_in_pr()
    state, rejected = update("t1", {"description": "new scope"}, by=ENGINEER)
    assert rejected == []
    held = row(state, "t1")
    assert held["description"] != "new scope"
    assert held["pending_scope"] == [{"by": ENGINEER, "text": "new scope"}]


@pytest.mark.feature("hold-scope-pending-pull-request-checks")
def test_a_second_description_change_while_held_appends_to_the_pending_list() -> None:
    claim_in_pr()
    update("t1", {"description": "first piece"}, by=ENGINEER)
    state, rejected = update("t1", {"description": "second piece"}, by=MASTER)
    assert rejected == []
    assert row(state, "t1")["pending_scope"] == [
        {"by": ENGINEER, "text": "first piece"},
        {"by": MASTER, "text": "second piece"},
    ]


@pytest.mark.feature("hold-scope-pending-pull-request-checks")
@pytest.mark.parametrize("sent", ["wider scope", {"by": "operator", "text": "wider scope"}])
def test_a_piece_sent_with_the_held_list_is_signed_by_its_writer(sent: str | dict[str, str]) -> None:
    claim_in_pr()
    first, _ = update("t1", {"description": "first piece"}, by=MASTER)
    before = row(first, "t1")["pending_scope"]
    state, rejected = update("t1", {"pending_scope": [*before, sent]}, by=ENGINEER)
    assert rejected == []
    assert row(state, "t1")["pending_scope"] == [
        {"by": MASTER, "text": "first piece"},
        {"by": ENGINEER, "text": "wider scope"},
    ]


@pytest.mark.feature("hold-scope-pending-pull-request-checks")
@pytest.mark.parametrize("sent", ["wider scope", [""], [{"by": "operator"}]])
def test_the_ledger_refuses_a_held_list_of_other_shapes(sent: object) -> None:
    op = {"op": "task_update", "id": "u1", "by": ENGINEER, "item": "tasks/t1", "fields": {"pending_scope": sent}}
    with pytest.raises(ValueError, match="^pending_scope must list held scope pieces$"):
        core.check_body({"ops": [op]})


@pytest.mark.feature("hold-scope-pending-pull-request-checks")
def test_a_description_change_off_pr_state_applies_at_once() -> None:
    state, rejected = update("t1", {"description": "open work"}, by=ENGINEER)
    assert rejected == []
    applied = row(state, "t1")
    assert applied["description"] == "open work"
    assert applied.get("pending_scope", []) == []


@pytest.mark.feature("hold-scope-pending-pull-request-checks")
def test_the_settle_write_applies_its_description_and_clears_pending_scope() -> None:
    claim_in_pr()
    update("t1", {"description": "held piece"}, by=ENGINEER)
    state, rejected = settle("t1", "settled text")
    assert rejected == []
    settled = row(state, "t1")
    assert settled["description"] == "settled text"
    assert settled["pending_scope"] == []


@pytest.mark.feature("hold-scope-pending-pull-request-checks")
def test_an_in_scope_comment_on_a_pr_task_is_held_and_not_added_to_the_thread() -> None:
    claim_in_pr()
    state, rejected = comment("t1", "In scope: handle retries", "c1")
    assert rejected == []
    held = row(state, "t1")
    assert held["comments"] == []
    assert held["pending_comments"] == {"c1": {"by": "operator", "text": "In scope: handle retries"}}


@pytest.mark.feature("hold-scope-pending-pull-request-checks")
def test_a_master_in_scope_comment_on_a_pr_task_is_held_too() -> None:
    claim_in_pr()
    state, rejected = comment("t1", "In scope: add the retry", "c2", by=MASTER)
    assert rejected == []
    held = row(state, "t1")
    assert held["comments"] == []
    assert held["pending_comments"] == {"c2": {"by": MASTER, "text": "In scope: add the retry"}}


@pytest.mark.feature("hold-scope-pending-pull-request-checks")
def test_a_non_scope_comment_on_a_pr_task_still_lands_at_once() -> None:
    claim_in_pr()
    state, rejected = comment("t1", "Status: waiting on CI", "c3", by=ENGINEER)
    assert rejected == []
    held = row(state, "t1")
    assert [entry["text"] for entry in held["comments"]] == ["Status: waiting on CI"]
    assert held.get("pending_comments", {}) == {}


@pytest.mark.feature("hold-scope-pending-pull-request-checks")
def test_the_settle_write_flushes_its_held_comment_under_the_original_author() -> None:
    claim_in_pr()
    comment("t1", "In scope: handle retries", "c1")
    update("t1", {"description": "held piece"}, by=ENGINEER)
    state, rejected = settle("t1", "held piece")
    assert rejected == []
    settled = row(state, "t1")
    assert (settled["pending_scope"], settled["pending_comments"]) == ([], {})
    [entry] = settled["comments"]
    assert (entry["by"], entry["text"]) == ("operator", "In scope: handle retries")


@pytest.mark.feature("hold-scope-pending-pull-request-checks")
def test_a_stale_consume_is_refused_and_a_later_addition_is_kept() -> None:
    claim_in_pr()
    first_state, _ = update("t1", {"description": "first piece"}, by=ENGINEER)
    observed = row(first_state, "t1")["pending_scope"]
    update("t1", {"description": "second piece"}, by=ENGINEER)
    state, rejected = settle("t1", "first piece", if_match={"pending_scope": observed, "pending_comments": {}})
    assert rejected == []
    held = row(state, "t1")
    assert [piece["text"] for piece in held["pending_scope"]] == ["first piece", "second piece"]
    assert held["description"] == ""


def swarm_update(task_id: str, fields: dict[str, Any], *, if_match: dict[str, Any], deadline: object) -> dict[str, Any]:
    """The write of the delivery step: checked as the ledger service checks it, then applied."""
    op = {"op": "task_update", "id": uuid4().hex, "by": "swarm", "item": f"tasks/{task_id}", "fields": fields}
    core.check_body({"ops": [{**op, "if_match": if_match}]})
    state, _ = core.sync(SLUG, ops=[{**op, "if_match": if_match}])
    found: dict[str, Any] = row(state, task_id)
    return found


def deliver() -> list[str]:
    """What one run of the delivery step released, with the checks of every pull request ended."""
    tools = SimpleNamespace(ledger=SimpleNamespace(update_task=swarm_update), inbox=Mock())
    ended = SimpleNamespace(running=False, checks_pending=False)
    values = {"doc": core.sync(SLUG)[0], "view": lambda url: ended, "tools": tools, "deadline": Mock()}
    step = cast(Callable[..., list[str]], vars(pending_scope)["_deliver_pending_scope"])
    return step(None, values.__getitem__)


@pytest.mark.feature("hold-scope-pending-pull-request-checks")
@pytest.mark.parametrize("by", [MASTER, ENGINEER])
@pytest.mark.parametrize("cleared", ["", " \n"])
def test_a_cleared_description_is_refused_and_the_task_behind_it_gets_its_release(cleared: str, by: str) -> None:
    update("t1", {"description": "first scope"})
    claim_in_pr()
    update("r1", {"state": "pr", "claimed_by": "engineer@abcdef-0004", "pr_url": f"{URL}9"})
    state, rejected = update("t1", {"description": cleared}, by=by)
    update("r1", {"description": "scope behind it"})
    assert deliver() == ["released pending scope on tasks/r1"]
    assert rejected == ["u-t1-1"]
    assert (row(state, "t1")["description"], row(state, "t1").get("pending_scope", [])) == ("first scope", [])
    assert any("description cannot be cleared" in warning for warning in state["_meta"]["warnings"])


def drop_held(by: str, kept: int) -> tuple[list[str], list[str]]:
    """The refused writes and the texts still held once ``by`` sent the held list with only its last pieces."""
    claim_in_pr()
    update("t1", {"description": "first piece"})
    first, _ = update("t1", {"description": "second piece"})
    pieces = row(first, "t1")["pending_scope"]
    state, rejected = update("t1", {"pending_scope": pieces[len(pieces) - kept :], "awaiting": ""}, by=by)
    return rejected, [piece["text"] for piece in row(state, "t1")["pending_scope"]]


@pytest.mark.feature("hold-scope-pending-pull-request-checks")
@pytest.mark.parametrize("kept", [0, 1])
def test_an_engineer_takes_no_held_piece_out(kept: int) -> None:
    assert drop_held(ENGINEER, kept) == (["u-t1-2"], ["first piece", "second piece"])


@pytest.mark.feature("hold-scope-pending-pull-request-checks")
@pytest.mark.parametrize("by", ["swarm", MASTER, SLAVE])
def test_the_swarm_a_master_and_a_slave_take_a_held_piece_out(by: str) -> None:
    assert drop_held(by, 1) == ([], ["second piece"])


@pytest.mark.feature("hold-scope-pending-pull-request-checks")
@pytest.mark.parametrize("by", [ENGINEER, MASTER, SLAVE])
def test_a_new_description_beside_the_unchanged_held_list_is_held(by: str) -> None:
    claim_in_pr()
    first, _ = update("t1", {"description": "first piece"})
    pieces = row(first, "t1")["pending_scope"]
    state, rejected = update("t1", {"description": "wider scope", "pending_scope": pieces}, by=by)
    assert rejected == []
    assert row(state, "t1")["description"] == ""
    assert row(state, "t1")["pending_scope"] == [*pieces, {"by": by, "text": "wider scope"}]


@pytest.mark.feature("hold-scope-pending-pull-request-checks")
def test_a_master_who_empties_the_held_list_has_the_new_description_held() -> None:
    claim_in_pr()
    update("t1", {"description": "first piece"}, by=ENGINEER)
    state, rejected = update("t1", {"description": "new scope", "pending_scope": []}, by=MASTER)
    assert rejected == []
    assert row(state, "t1")["description"] == ""
    assert row(state, "t1")["pending_scope"] == [{"by": MASTER, "text": "new scope"}]


def send_held(entries: dict[str, dict[str, str]], by: str) -> dict[str, dict[str, str]]:
    op = {
        "op": "task_update",
        "id": "held-1",
        "by": by,
        "item": "tasks/t1",
        "fields": {"pending_comments": entries},
    }
    state, rejected = core.sync(SLUG, ops=[op])
    assert rejected == []
    held: dict[str, dict[str, str]] = row(state, "t1")["pending_comments"]
    return held


def rulings_after_settle() -> tuple[list[str], list[str]]:
    state, rejected = settle("t1", "settled text")
    assert rejected == []
    task = row(state, "t1")
    return [c["id"] for c in trace_plan.rulings(task)], [c["id"] for c in trace_plan.coverage_rulings(task)]


@pytest.mark.feature("hold-scope-pending-pull-request-checks")
@pytest.mark.parametrize("claimed", [MASTER, SLAVE, "operator"])
def test_an_engineers_held_comment_under_another_name_is_signed_by_the_engineer(claimed: str) -> None:
    claim_in_pr()
    sent = {
        "c1": {"by": claimed, "text": "In scope: add the retry"},
        "c2": {"by": claimed, "text": "Covered: the retry"},
    }
    held = send_held(sent, by=ENGINEER)
    assert {entry_id: entry["by"] for entry_id, entry in held.items()} == {"c1": ENGINEER, "c2": ENGINEER}
    assert rulings_after_settle() == ([], [])


@pytest.mark.feature("hold-scope-pending-pull-request-checks")
def test_relay_marks_sent_with_a_held_comment_are_dropped() -> None:
    claim_in_pr()
    marks = {"relayed_by": MASTER, "relayed_from": "master pane", "quote": "In scope: add the retry"}
    held = send_held({"c1": {"by": "operator", "text": "In scope: add the retry", **marks}}, by=ENGINEER)
    assert held == {"c1": {"by": ENGINEER, "text": "In scope: add the retry"}}
    assert rulings_after_settle() == ([], [])


@pytest.mark.feature("hold-scope-pending-pull-request-checks")
def test_changed_text_on_a_held_ruling_is_signed_by_the_one_who_changed_it() -> None:
    claim_in_pr()
    comment("t1", "In scope: add the retry", "c1", by=MASTER)
    held = send_held({"c1": {"by": MASTER, "text": "In scope: add anything"}}, by=ENGINEER)
    assert held == {"c1": {"by": ENGINEER, "text": "In scope: add anything"}}
    assert rulings_after_settle() == ([], [])


@pytest.mark.feature("hold-scope-pending-pull-request-checks")
def test_held_rulings_sent_back_unchanged_keep_their_author_and_marks() -> None:
    claim_in_pr()
    words = "In scope: retry failed sends"
    operator_words.record(MASTER, words)
    join = {"op": "join", "id": "j1", "by": MASTER, "role": "orchestrator"}
    relay = {"op": "relay", "id": "c1", "by": MASTER, "item": "tasks/t1", "text": words, "quote": words}
    _, rejected = core.sync(SLUG, ops=[join, relay])
    assert rejected == []
    state, _ = comment("t1", "In scope: add the retry", "c2", by=MASTER)
    before = row(state, "t1")["pending_comments"]
    assert before["c1"]["relayed_by"] == MASTER
    held = send_held({**before, "c3": {"by": ENGINEER, "text": "Status: waiting on checks"}}, by=ENGINEER)
    assert held == {**before, "c3": {"by": ENGINEER, "text": "Status: waiting on checks"}}
    assert rulings_after_settle() == (["c1", "c2"], [])
    thread = row(core.sync(SLUG)[0], "t1")["comments"]
    assert {c["id"]: c["by"] for c in thread} == {"c1": "operator", "c2": MASTER, "c3": ENGINEER}


@pytest.mark.feature("hold-scope-pending-pull-request-checks")
@pytest.mark.parametrize("by", [MASTER, SLAVE, "operator"])
def test_a_master_a_slave_and_the_operator_still_rule_through_a_held_comment(by: str) -> None:
    claim_in_pr()
    sent = {"c1": {"by": by, "text": "In scope: add the retry"}, "c2": {"by": by, "text": "Covered: the retry"}}
    assert send_held(sent, by=by) == sent
    assert rulings_after_settle() == (["c1"], ["c2"])
