"""Task update grading at the assignment boundary: staged specification, held thin work and withdrawn planners."""

import copy
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock, call

import pytest

from scripts.swarm_ledger import ledger_core, ledger_enhancement, ledger_tasks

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
        meta={}, refused=[], dirty=False, record=lambda *args, **kwargs: None, stamp=lambda *args: None, slug="proof"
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


PHASE_ADD = {
    "op": "phase_add",
    "id": "thin-phase-t1",
    "by": "swarm",
    "phase": "enhance-t1",
    "title": "Plan the thin task",
    "planning": "manual",
    "not_duplicate": "A separate thin task needs planning.",
}
MOVE = {"op": "task_update", "id": "thin-move-t1", "by": "swarm", "item": "tasks/t1", "fields": {"phase": "enhance-t1"}}
GRADE = {"op": "task_grade", "id": "g1", "by": "swarm", "item": "tasks/t1"}
CHANGED = "task t1 release records changed"
LATE = "task t1 no longer accepts enhancement completion"


def task_add(phase: str, description: str) -> dict[str, Any]:
    return {
        "op": "task_add",
        "id": "thin-add-t1",
        "by": "swarm",
        "task": "enhance-t1",
        "title": "Plan the thin task",
        "lane": "plan",
        "kind": "plan",
        "phase": phase,
        "description": "Write a full plan section before an engineer claims this task. One. Two. "
        f"Its current description: {description}",
        "enhances": "t1",
        "not_duplicate": "A separate thin task needs planning.",
    }


def recorded(monkeypatch: pytest.MonkeyPatch, applies: bool) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    checked: list[dict[str, Any]] = []
    applied: list[dict[str, Any]] = []

    def apply_op(doc: dict[str, Any], op: dict[str, Any], ctx: Any) -> bool:
        applied.append(op)
        return applies

    monkeypatch.setattr(ledger_core, "check_op", checked.append)
    monkeypatch.setattr(ledger_core, "apply_op", apply_op)
    return checked, applied


def enhancement(by: str, value: str, **extra: Any) -> dict[str, Any]:
    op = {"op": "task_enhancement", "id": "e1", "by": by, "item": "tasks/t1", "enhancement": value, **extra}
    ledger_enhancement.check(op)
    return op


def released(target: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any]]:
    plans = [planner(claimed_by=PLANNER, claim_generation=2), planner(id="enhance-old", state="open")]
    snapshots = [ledger_enhancement.plan_snapshot(plan) for plan in plans]
    return ledger(target, *plans), plans, enhancement(MASTER, "skipped", release=snapshots)


def releasable(**fields: Any) -> dict[str, Any]:
    return {"id": "t1", "lane": "eng", "state": "open", "description": COMPLETE, **fields}


def refusing() -> Any:
    ctx = Mock()
    ctx.refused = []
    return ctx


@pytest.mark.feature("swarm-unfrozen-task-grading")
def test_planning_a_phaseless_thin_task_adds_its_phase_moves_it_and_adds_its_planner(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    checked, applied = recorded(monkeypatch, True)
    task = {"id": "t1", "description": "Old text."}
    assert ledger_enhancement.planning(ledger(task), task, ["One.", "Two."], context()) is True
    expected = [PHASE_ADD, MOVE, task_add("enhance-t1", "Old text.")]
    assert checked == expected
    assert applied == expected


@pytest.mark.feature("swarm-unfrozen-task-grading")
def test_planning_a_phased_thin_task_adds_only_its_planner_in_that_phase(monkeypatch: pytest.MonkeyPatch) -> None:
    checked, applied = recorded(monkeypatch, True)
    task = {"id": "t1", "phase": "p1"}
    assert ledger_enhancement.planning(ledger(task), task, ["One.", "Two."], context()) is True
    assert checked == [task_add("p1", "none.")]
    assert applied == [task_add("p1", "none.")]


@pytest.mark.feature("swarm-unfrozen-task-grading")
def test_planning_stops_at_the_first_refused_operation(monkeypatch: pytest.MonkeyPatch) -> None:
    checked, applied = recorded(monkeypatch, False)
    task = {"id": "t1"}
    assert ledger_enhancement.planning(ledger(task), task, ["One.", "Two."], context()) is False
    assert checked == [PHASE_ADD]
    assert applied == [PHASE_ADD]


@pytest.mark.feature("swarm-unfrozen-task-grading")
def test_resuming_a_withdrawn_planner_without_a_generation_starts_it_at_one() -> None:
    plan = planner(claimed_by=PLANNER, out_of_scope=True, enhancement_withdrawn=True)
    task = {"id": "t1"}
    ctx = Mock()
    assert ledger_enhancement.planning(ledger(task, plan), task, ["One."], ctx) is True
    assert plan == {**planner(), "state": "open", "claimed_by": "", "out_of_scope": False, "claim_generation": 1}
    assert ctx.stamp.call_args_list == [call("tasks/enhance-t1/out_of_scope", "swarm")]
    assert ctx.record.call_args_list == [call("swarm", "enhancement resumed", "tasks/enhance-t1")]


@pytest.mark.feature("swarm-unfrozen-task-grading")
def test_a_plan_snapshot_reads_every_release_field() -> None:
    plan = planner(claimed_by=PLANNER, claim_generation="3", done=1, out_of_scope="yes", title="Extra")
    assert ledger_enhancement.plan_snapshot(plan) == {
        "id": "enhance-t1",
        "enhances": "t1",
        "state": "claimed",
        "claimed_by": PLANNER,
        "claim_generation": 3,
        "done": True,
        "out_of_scope": True,
    }


@pytest.mark.feature("swarm-unfrozen-task-grading")
def test_a_bare_plan_snapshot_takes_the_open_defaults() -> None:
    assert ledger_enhancement.plan_snapshot({"id": "enhance-t1"}) == {
        "id": "enhance-t1",
        "enhances": "",
        "state": "open",
        "claimed_by": "",
        "claim_generation": 0,
        "done": False,
        "out_of_scope": False,
    }


@pytest.mark.feature("swarm-unfrozen-task-grading")
def test_a_current_release_withdraws_every_plan_in_any_order() -> None:
    target = releasable()
    doc, plans, op = released(target)
    ctx = refusing()
    assert ledger_enhancement.release(doc, target, op, ctx) is True
    assert [(plan["out_of_scope"], plan["enhancement_withdrawn"]) for plan in plans] == [(True, True), (True, True)]
    assert ctx.refused == []


@pytest.mark.feature("swarm-unfrozen-task-grading")
@pytest.mark.parametrize(
    "fields",
    [
        {"state": "claimed"},
        {"out_of_scope": True},
        {"branch": "b1"},
        {"pr_url": "https://github.com/acme/app/pull/1"},
        {"frozen": True},
        {"description": "Thin."},
    ],
)
def test_a_protected_frozen_or_thin_target_refuses_its_release(fields: dict[str, Any]) -> None:
    target = releasable(**fields)
    doc, plans, op = released(target)
    before = copy.deepcopy(plans)
    ctx = refusing()
    assert ledger_enhancement.release(doc, target, op, ctx) is False
    assert ctx.refused == [CHANGED]
    assert plans == before


@pytest.mark.feature("swarm-unfrozen-task-grading")
def test_a_stale_release_snapshot_is_refused_through_apply() -> None:
    target = releasable(enhancement="needed")
    doc, plans, op = released(target)
    op["release"][0]["claim_generation"] = 3
    before = copy.deepcopy(plans)
    ctx = refusing()
    assert ledger_enhancement.release(doc, target, op, ctx) is False
    assert ledger_enhancement.apply(doc, op, ctx) is False
    assert ctx.refused == [CHANGED, CHANGED]
    assert (plans, target["enhancement"]) == (before, "needed")


@pytest.mark.feature("swarm-unfrozen-task-grading")
@pytest.mark.parametrize("by", [MASTER, "operator"])
def test_the_master_or_operator_plans_an_enhancement_nobody_asked_for(by: str) -> None:
    target: dict[str, Any] = {"id": "t1", "lane": "eng", "state": "open", "enhancement": ""}
    ctx = context()
    assert ledger_enhancement.apply(ledger(target), enhancement(by, "planned"), ctx) is True
    assert (ctx.refused, target["enhancement"]) == ([], "planned")


@pytest.mark.feature("swarm-unfrozen-task-grading")
@pytest.mark.parametrize("fields", [{"enhancement": ""}, {"state": "done"}, {"frozen": True}])
def test_a_closing_planner_cannot_plan_a_target_that_no_longer_needs_it(fields: dict[str, Any]) -> None:
    target: dict[str, Any] = {"id": "t1", "lane": "eng", "state": "open", "enhancement": "needed", **fields}
    before = dict(target)
    ctx = context()
    closed = planner(claimed_by=PLANNER, state="done")
    assert ledger_enhancement.apply(ledger(target, closed), enhancement(PLANNER, "planned"), ctx) is False
    assert ctx.refused == [LATE]
    assert target == before


@pytest.mark.feature("swarm-unfrozen-task-grading")
def test_a_closing_planner_plans_a_target_that_still_needs_it() -> None:
    target: dict[str, Any] = {"id": "t1", "lane": "eng", "state": "open", "enhancement": "needed"}
    ctx = context()
    closed = planner(claimed_by=PLANNER, state="done")
    assert ledger_enhancement.apply(ledger(target, closed), enhancement(PLANNER, "planned"), ctx) is True
    assert (ctx.refused, target["enhancement"]) == ([], "planned")


@pytest.mark.feature("swarm-unfrozen-task-grading")
def test_a_swarm_needed_mark_on_frozen_work_is_refused() -> None:
    target: dict[str, Any] = {"id": "t1", "lane": "eng", "state": "open", "enhancement": "", "frozen": True}
    ctx = context()
    assert ledger_enhancement.apply(ledger(target), enhancement("swarm", "needed", expected=""), ctx) is False
    assert ctx.refused == ["task t1 no longer needs unfrozen grading"]
    assert target["enhancement"] == ""


@pytest.mark.feature("swarm-unfrozen-task-grading")
def test_a_closed_planner_put_out_of_scope_closed_nothing() -> None:
    closed = planner(claimed_by=PLANNER, state="done")
    assert ledger_enhancement.closed_by(ledger(closed), "t1", PLANNER) is True
    closed["out_of_scope"] = True
    assert ledger_enhancement.closed_by(ledger(closed), "t1", PLANNER) is False


@pytest.mark.feature("swarm-unfrozen-task-grading")
@pytest.mark.parametrize("fields", [{"done": True}, {"out_of_scope": True}])
def test_a_done_or_out_of_scope_plan_is_never_withdrawn(fields: dict[str, Any]) -> None:
    plan = planner(claimed_by=PLANNER, **fields)
    before = dict(plan)
    ctx = Mock()
    ledger_enhancement.withdraw(plan, ctx)
    assert plan == before
    ctx.stamp.assert_not_called()
    ctx.record.assert_not_called()


@pytest.mark.feature("swarm-unfrozen-task-grading")
@pytest.mark.parametrize(
    "op",
    [
        {**GRADE, "extra": 1},
        {**GRADE, "item": "tasks/t1/x"},
        {**GRADE, "by": 7},
        {
            "op": "task_enhancement",
            "id": "e1",
            "by": MASTER,
            "item": "tasks/t1",
            "enhancement": "needed",
            "release": [],
        },
        {
            "op": "task_enhancement",
            "id": "e1",
            "by": MASTER,
            "item": "tasks/t1",
            "enhancement": "skipped",
            "release": "",
        },
        {
            "op": "task_enhancement",
            "id": "e1",
            "by": MASTER,
            "item": "tasks/t1",
            "enhancement": "skipped",
            "release": [{}],
        },
    ],
)
def test_a_misshapen_grade_or_release_names_the_operation_shape(op: dict[str, Any]) -> None:
    with pytest.raises(ValueError) as raised:
        ledger_enhancement.check(op)
    assert raised.value.args == (ledger_enhancement.SHAPE,)


@pytest.mark.feature("swarm-unfrozen-task-grading")
def test_grading_frozen_work_on_a_ledger_without_tasks_withdraws_nothing() -> None:
    assert ledger_enhancement.grade({}, {"id": "t1", "frozen": True}, context()) is True
