import pytest

from tests.swarm_ledger.test_task_split import ENGINEER, ledger_dir, row, update  # noqa: F401

pytestmark = pytest.mark.unit

URL = "https://github.com/o/r/pull/9"


def claim_in_pr(task_id: str = "t1") -> None:
    update(task_id, {"state": "pr", "claimed_by": ENGINEER, "pr_url": URL})


@pytest.mark.feature("hold-scope-pending-pull-request-checks")
def test_a_description_change_on_a_pr_task_is_held_as_pending_scope():
    claim_in_pr()
    state, rejected = update("t1", {"description": "new scope"}, by=ENGINEER)
    assert rejected == []
    held = row(state, "t1")
    assert held["description"] != "new scope"
    assert held["pending_scope"] == ["new scope"]


@pytest.mark.feature("hold-scope-pending-pull-request-checks")
def test_a_second_description_change_while_held_appends_to_the_pending_list():
    claim_in_pr()
    update("t1", {"description": "first piece"}, by=ENGINEER)
    state, rejected = update("t1", {"description": "second piece"}, by=ENGINEER)
    assert rejected == []
    assert row(state, "t1")["pending_scope"] == ["first piece", "second piece"]


@pytest.mark.feature("hold-scope-pending-pull-request-checks")
def test_a_description_change_off_pr_state_applies_at_once():
    state, rejected = update("t1", {"description": "open work"}, by=ENGINEER)
    assert rejected == []
    applied = row(state, "t1")
    assert applied["description"] == "open work"
    assert applied.get("pending_scope", []) == []


@pytest.mark.feature("hold-scope-pending-pull-request-checks")
def test_the_settle_write_applies_its_description_and_clears_pending_scope():
    claim_in_pr()
    update("t1", {"description": "held piece"}, by=ENGINEER)
    state, rejected = update("t1", {"description": "settled text", "pending_scope": []}, by="swarm")
    assert rejected == []
    settled = row(state, "t1")
    assert settled["description"] == "settled text"
    assert settled["pending_scope"] == []
