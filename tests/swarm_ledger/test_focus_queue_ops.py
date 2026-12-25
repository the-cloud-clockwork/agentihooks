"""The focus op keeps one ordered queue: only replaces it, top and bottom place a target."""

import pytest

from scripts.swarm_ledger import ledger_core as core
from tests.swarm_ledger.test_ledger_freezes import focus_on, freeze_ledger, targets, write  # noqa: F401

pytestmark = [pytest.mark.unit, pytest.mark.feature("swarm-focus")]


def test_focus_only_replaces_every_other_focus() -> None:
    focus_on("plans/a")
    focus_on("tasks/t2")
    state, rejected = focus_on("phases/p2", only=True)
    assert rejected == []
    assert targets(state) == [("focus", "phases/p2")]


def test_focus_top_and_bottom_set_the_queue_order() -> None:
    focus_on("plans/a")
    focus_on("tasks/t2", position="top")
    state, _ = focus_on("phases/p1", position="bottom")
    assert targets(state) == [("focus", "tasks/t2"), ("focus", "plans/a"), ("focus", "phases/p1")]
    state, _ = focus_on("phases/p1", position="top")
    assert targets(state) == [("focus", "phases/p1"), ("focus", "tasks/t2"), ("focus", "plans/a")]
    assert state["_meta"]["events"][-1]["kind"] == "focused"


@pytest.mark.parametrize(
    "fields, message",
    [
        ({"verb": "focus", "position": "middle"}, "position is top or bottom and only is true or false"),
        ({"verb": "focus", "only": "yes"}, "position is top or bottom and only is true or false"),
    ],
)
def test_a_malformed_queue_field_is_refused_at_check(fields: dict[str, object], message: str) -> None:
    with pytest.raises(ValueError) as raised:
        core.check_op({"op": "freeze_set", "id": "f1", "target": "plans/a", **fields})
    assert str(raised.value) == message


def test_focus_bottom_moves_a_queued_target_to_the_end_and_a_plain_refocus_keeps_its_place() -> None:
    focus_on("tasks/t1")
    focus_on("tasks/t2")
    state, _ = focus_on("tasks/t1")
    assert targets(state) == [("focus", "tasks/t1"), ("focus", "tasks/t2")]
    state, _ = focus_on("tasks/t1", position="bottom")
    assert targets(state) == [("focus", "tasks/t2"), ("focus", "tasks/t1")]


def test_the_queue_the_op_writes_is_the_claim_order() -> None:
    from scripts.swarm import focus_budget

    focus_on("tasks/t1")
    state, _ = focus_on("tasks/t2", position="top")
    assert focus_budget.ranks(state) == {"t1": 1, "t2": 0}


def test_an_unfrozen_task_waits_for_the_open_focus_before_it_may_be_claimed() -> None:
    from scripts.swarm import freeze as gate
    from scripts.swarm_ledger.repository import hierarchy

    focus_on("tasks/t2")
    focus_on("tasks/t1")
    state, _ = write("freeze_clear", target="tasks/t1")
    graph = hierarchy.project(state)[0]
    first = next(row for row in state["tasks"] if row["id"] == "t1")
    assert gate.claim_gate(first, state, graph, "")


def test_only_must_be_a_boolean() -> None:
    with pytest.raises(ValueError) as raised:
        core.check_op({"op": "freeze_set", "id": "f1", "verb": "focus", "target": "plans/a", "only": 1})
    assert str(raised.value) == "position is top or bottom and only is true or false"
