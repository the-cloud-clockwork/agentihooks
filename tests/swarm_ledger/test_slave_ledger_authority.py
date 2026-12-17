"""The slave answers questions, joins as orchestrator and adds master artifacts like its master."""

from typing import Any

import pytest

from scripts.swarm_ledger import ledger_artifacts, ledger_authority, ledger_gate, ledger_tasks
from tests.swarm_ledger.test_ledger_answer import SLUG, answer, core, make_ledger

SLAVE = "slave@a1b2c3-0001"


def _slave_joined() -> tuple[str, dict[str, Any]]:
    question = make_ledger()
    state, rejected = core.sync(SLUG, ops=[{"op": "join", "id": "j3", "by": SLAVE, "role": "orchestrator"}])
    assert rejected == []
    return question, state


@pytest.mark.feature("slave-master-authority")
def test_the_slave_joins_as_orchestrator_and_answers_a_ledger_question() -> None:
    question, state = _slave_joined()
    assert state["_meta"]["members"][SLAVE]["role"] == "orchestrator"
    state, rejected = core.sync(SLUG, ops=[answer(1, question, by=SLAVE)])
    assert rejected == []
    assert state["questions"][0]["answers"][-1]["by"] == SLAVE


@pytest.mark.feature("slave-master-authority")
def test_the_slave_may_join_as_orchestrator(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ledger_authority, "resolve_name", lambda name: name)
    op = {"by": SLAVE, "op": "join", "role": "orchestrator"}
    assert ledger_authority.refusal(SLAVE, op) == ""


@pytest.mark.feature("slave-master-authority")
def test_the_joined_slave_adds_a_master_artifact_and_records_outage_evidence() -> None:
    _, state = _slave_joined()
    members = state["_meta"]["members"]
    assert ledger_artifacts.refusal({"tasks": []}, {"by": SLAVE, "task": "master", "plan": True}, members) == ""
    outage = {"op": "task_update", "by": SLAVE, "item": "tasks/t1", "fields": {"batching_outage": {}}}
    assert ledger_tasks.outage_refusal(outage, state["_meta"]) == ""


@pytest.mark.feature("slave-master-authority")
def test_the_joined_slave_writes_a_focus() -> None:
    _, state = _slave_joined()
    target = f"phases/{state['phases'][0]['id']}"
    focus = {"op": "freeze_set", "id": "f1", "by": SLAVE, "verb": "focus", "target": target}
    state, rejected = core.sync(SLUG, ops=[focus])
    assert rejected == []
    assert [row["by"] for row in state["freezes"]] == [SLAVE]


@pytest.mark.feature("slave-master-authority")
def test_the_ledger_owner_is_the_master_when_master_and_slave_are_both_orchestrators() -> None:
    members = {SLAVE: {"role": "orchestrator"}, "master@a1b2c3-0001": {"role": "orchestrator"}}
    assert ledger_gate.orchestrator(members) == "master@a1b2c3-0001"
    assert ledger_gate.orchestrator({SLAVE: {"role": "orchestrator"}}) == SLAVE


@pytest.mark.feature("slave-master-authority")
def test_the_slave_grades_a_task() -> None:
    from unittest.mock import Mock

    from scripts.swarm_ledger import ledger_enhancement

    target = {"id": "t1", "lane": "eng", "state": "open", "description": "Thin.", "frozen": True}
    doc = {"tasks": [target], "phases": [], "plans": [], "slices": [], "freezes": []}
    ctx = Mock()
    ctx.refused = []
    grading = {"op": "task_grade", "id": "g1", "by": SLAVE, "item": "tasks/t1"}
    assert ledger_enhancement.apply(doc, grading, ctx) is True
