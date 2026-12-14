from typing import Any

import pytest

from scripts.swarm_ledger import ledger_core as core
from tests.swarm_ledger.test_task_split import ENGINEER, MASTER, SLUG, ledger_dir, row, update  # noqa: F401

pytestmark = pytest.mark.unit

URL = "https://github.com/o/r/pull/9"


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
    assert held["pending_scope"] == ["new scope"]


@pytest.mark.feature("hold-scope-pending-pull-request-checks")
def test_a_second_description_change_while_held_appends_to_the_pending_list() -> None:
    claim_in_pr()
    update("t1", {"description": "first piece"}, by=ENGINEER)
    state, rejected = update("t1", {"description": "second piece"}, by=ENGINEER)
    assert rejected == []
    assert row(state, "t1")["pending_scope"] == ["first piece", "second piece"]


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
    assert held["pending_scope"] == ["first piece", "second piece"]
    assert held["description"] == ""
