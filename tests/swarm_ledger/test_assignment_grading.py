"""Task update grading at the assignment boundary: staged specification, held thin work and withdrawn planners."""

from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock, call

import pytest

from scripts.swarm_ledger import ledger_enhancement, ledger_tasks

MASTER, ENGINEER, PLANNER = "master@a1b2c3-0001", "engineer@a1b2c3-0003", "planner@a1b2c3-0002"
COMPLETE = "word " * 40 + "\nProof: the stored outcome passes."
WITHDRAWN = "tasks/enhance-t1 enhancement planning was withdrawn"
SPECIFIED = {
    "description": "New text.",
    "territory": "scripts/swarm",
    "kind": "code",
    "contract": {"done_when": "Done when CI passes."},
    "lane": "ci",
    "phase": "p1",
    "slice": "s1",
    "plan_slice": "ps1",
    "branch": "b1",
    "pr_url": "https://github.com/acme/app/pull/1",
    "merged_into": "dev",
}


def context() -> Any:
    return SimpleNamespace(
        meta={}, refused=[], dirty=False, record=lambda *args, **kwargs: None, stamp=lambda *args: None
    )


def ledger(*rows: dict[str, Any]) -> dict[str, Any]:
    return {"tasks": list(rows), "phases": [], "plans": [], "slices": [], "freezes": []}


def planner(**fields: Any) -> dict[str, Any]:
    return {"id": "enhance-t1", "lane": "plan", "kind": "plan", "state": "claimed", "enhances": "t1", **fields}


def write(task_id: str, by: str, **fields: Any) -> dict[str, Any]:
    return {"op": "task_update", "id": "u1", "by": by, "item": f"tasks/{task_id}", "fields": fields}


@pytest.mark.feature("swarm-unfrozen-task-grading")
def test_an_assignment_stages_only_its_specification_fields_before_grading() -> None:
    task: dict[str, Any] = {"id": "t1", "state": "open", "lane": "eng", "description": "Old."}
    fields = {"state": "claimed", "claimed_by": ENGINEER, "title": "Other title", **SPECIFIED}
    op = {"op": "task_update", "by": MASTER, "item": "tasks/t1", "fields": fields}
    ctx = Mock()
    ctx.dirty = False
    ledger_tasks._stage_grading(task, fields, op, ctx)
    assert task == {"id": "t1", "state": "open", **SPECIFIED}
    assert {found.args for found in ctx.stamp.call_args_list} == {(f"tasks/t1/{key}", MASTER) for key in SPECIFIED}
    assert ctx.dirty is True


@pytest.mark.feature("swarm-unfrozen-task-grading")
@pytest.mark.parametrize(
    "task,fields",
    [
        ({"id": "t1", "state": "claimed", "claimed_by": ENGINEER}, {"description": "New text."}),
        ({"id": "t1", "state": "open"}, {"state": "done", "claimed_by": ENGINEER, "description": "New text."}),
    ],
)
def test_a_write_that_is_not_an_assignment_stages_nothing(task: dict[str, Any], fields: dict[str, Any]) -> None:
    before = dict(task)
    ctx = Mock()
    ledger_tasks._stage_grading(task, fields, {"op": "task_update", "by": MASTER, "item": "tasks/t1"}, ctx)
    assert task == before
    ctx.stamp.assert_not_called()


@pytest.mark.feature("swarm-unfrozen-task-grading")
def test_a_withdrawn_planner_cannot_close_its_plan() -> None:
    plan = planner(claimed_by=PLANNER, out_of_scope=True, enhancement_withdrawn=True)
    doc = ledger({"id": "t1", "lane": "eng", "state": "open"}, plan)
    ctx = context()
    assert ledger_tasks._update(doc, write("enhance-t1", PLANNER, state="done"), ctx) is False
    assert ctx.refused == [WITHDRAWN]
    assert (plan["state"], plan["claimed_by"]) == ("claimed", PLANNER)


@pytest.mark.feature("swarm-unfrozen-task-grading")
@pytest.mark.parametrize(
    "row,fields",
    [
        (planner(claimed_by=PLANNER), {"state": "done"}),
        (planner(claimed_by=PLANNER, out_of_scope=True), {"state": "blocked"}),
        ({"id": "enhance-t1", "lane": "eng", "state": "claimed", "out_of_scope": True}, {"state": "done"}),
    ],
)
def test_only_closing_withdrawn_planning_is_refused_as_withdrawn(row: dict[str, Any], fields: dict[str, Any]) -> None:
    ctx = context()
    ledger_tasks._update(
        ledger({"id": "t1", "lane": "eng", "state": "open"}, row), write("enhance-t1", PLANNER, **fields), ctx
    )
    assert WITHDRAWN not in ctx.refused


@pytest.mark.feature("swarm-unfrozen-task-grading")
def test_claiming_thin_work_through_a_task_update_is_held() -> None:
    target: dict[str, Any] = {"id": "t1", "lane": "eng", "state": "open", "description": "Thin."}
    doc = ledger(target, planner(state="open"))
    ctx = context()
    assert ledger_tasks._update(doc, write("t1", MASTER, state="claimed", claimed_by=ENGINEER), ctx) is False
    assert ctx.refused == ["task t1 is held for unfrozen grading"]
    assert (target["state"], target.get("claimed_by"), target["enhancement"]) == ("open", None, "needed")


@pytest.mark.feature("swarm-unfrozen-task-grading")
def test_a_claim_that_completes_the_specification_is_graded_on_the_new_text() -> None:
    target: dict[str, Any] = {"id": "t1", "lane": "eng", "state": "open", "description": "Thin."}
    ctx = context()
    op = write("t1", MASTER, state="claimed", claimed_by=ENGINEER, description=COMPLETE)
    assert ledger_tasks._update(ledger(target), op, ctx) is True
    assert ctx.refused == []
    assert (target["state"], target["claimed_by"], target["description"]) == ("claimed", ENGINEER, COMPLETE)
    assert "enhancement" not in target


@pytest.mark.feature("swarm-unfrozen-task-grading")
def test_an_assignment_stages_no_specification_field_it_leaves_unchanged() -> None:
    task: dict[str, Any] = {"id": "t1", "state": "open", "lane": "eng", "description": "Old.", "territory": "x"}
    fields = {"state": "claimed", "claimed_by": ENGINEER, "description": "New text.", "territory": "x"}
    ctx = Mock()
    ctx.dirty = False
    ledger_tasks._stage_grading(task, fields, write("t1", MASTER, **fields), ctx)
    assert task == {"id": "t1", "state": "open", "lane": "eng", "description": "New text.", "territory": "x"}
    assert [found.args for found in ctx.stamp.call_args_list] == [("tasks/t1/description", MASTER)]


@pytest.mark.feature("swarm-unfrozen-task-grading")
@pytest.mark.parametrize(
    "task,fields,expected",
    [
        ({"state": "done", "claimed_by": ENGINEER}, {"claimed_by": PLANNER}, False),
        ({"state": "claimed", "claimed_by": ENGINEER}, {"state": "claimed"}, False),
        ({}, {"state": "claimed"}, True),
        ({}, {"claimed_by": ENGINEER}, True),
    ],
)
def test_assigning_reads_the_task_state_when_the_write_names_none(
    task: dict[str, Any], fields: dict[str, Any], expected: bool
) -> None:
    assert ledger_enhancement.assigning(task, fields) is expected


@pytest.mark.feature("swarm-unfrozen-task-grading")
def test_a_reassigned_claim_is_graded_as_open_work_and_held(monkeypatch: pytest.MonkeyPatch) -> None:
    graded: list[list[str]] = []

    def mark(doc: dict[str, Any], task: dict[str, Any], problems: list[str], ctx: Any) -> bool:
        graded.append(problems)
        return bool(problems)

    monkeypatch.setattr(ledger_enhancement, "mark", mark)
    task: dict[str, Any] = {
        "id": "t1",
        "lane": "eng",
        "state": "claimed",
        "claimed_by": ENGINEER,
        "description": "Thin.",
    }
    ctx = context()
    assert ledger_enhancement.assignment(ledger(task), task, {"claimed_by": PLANNER}, ctx) is True
    assert [bool(problems) for problems in graded] == [True]
    assert ctx.refused == ["task t1 is held for unfrozen grading"]


@pytest.mark.feature("swarm-unfrozen-task-grading")
def test_a_refused_enhancement_identity_holds_the_task_unmarked() -> None:
    task: dict[str, Any] = {"id": "t1", "lane": "eng", "state": "open"}
    ctx = context()
    other = {"id": "enhance-t1", "lane": "plan", "state": "open", "enhances": "t9"}
    assert ledger_enhancement.mark(ledger(task, other), task, ["thin"], ctx) is True
    assert "enhancement" not in task
    assert ctx.refused == ["enhancement identity for task t1 is already used"]


@pytest.mark.feature("swarm-unfrozen-task-grading")
def test_a_planned_mark_stamps_and_records_the_needed_enhancement(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ledger_enhancement, "planning", lambda *args: True)
    task: dict[str, Any] = {"id": "t1"}
    ctx = Mock()
    assert ledger_enhancement.mark(ledger(task), task, ["thin"], ctx) is True
    assert task["enhancement"] == "needed"
    assert ctx.stamp.call_args_list == [call("tasks/t1/enhancement", "swarm")]
    assert ctx.record.call_args_list == [call("swarm", "enhancement set", "tasks/t1", text="needed")]


@pytest.mark.feature("swarm-unfrozen-task-grading")
def test_a_batch_mark_without_an_item_names_the_empty_task() -> None:
    mark = {"op": "task_enhancement", "by": "swarm", "enhancement": "needed", "expected": None}
    assert ledger_enhancement.atomic([{"id": "thin-phase-", "by": "swarm"}, mark]) is True
