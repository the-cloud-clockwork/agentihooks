"""Frozen enhancement withdrawal in the thin task pass: one task grade per frozen target with live planning."""

from collections.abc import Mapping, Sequence
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.swarm.ledger_client import LedgerRefused
from scripts.tick import view
from scripts.tick.adapters.fakes import FakeLedger
from scripts.tick.deadline import Deadline
from scripts.tick.steps import thin

FROZEN = {"t1", "t2", "t3"}


def available(task: dict[str, Any]) -> bool:
    return task["id"] not in FROZEN


def planner(target: str, **fields: Any) -> dict[str, Any]:
    return {"id": f"enhance-{target}", "lane": "plan", "kind": "plan", "state": "open", "enhances": target, **fields}


def work(task_id: str, **fields: Any) -> dict[str, Any]:
    return {"id": task_id, "lane": "eng", "state": "open", **fields}


def grade(target: str) -> tuple[list[dict[str, str]]]:
    return ([{"op": "task_grade", "id": f"thin-withdraw-{target}", "by": "swarm", "item": f"tasks/{target}"}],)


class Refusing(FakeLedger):
    def mutate(self, operations: Sequence[Mapping[str, object]], *, deadline: Deadline) -> object:
        super().mutate(operations, deadline=deadline)
        raise LedgerRefused("stale")


@pytest.mark.feature("swarm-unfrozen-task-grading")
@pytest.mark.parametrize("state", ["open", "claimed", "parked", "blocked"])
def test_each_frozen_target_with_live_planning_gets_one_grade_in_order(state: str) -> None:
    tasks = [work("t2"), work("t1"), planner("t2", state=state), planner("t1"), planner("t1", id="enhance-t1-b")]
    ledger = FakeLedger()
    deadline = Deadline.after(5)
    lines = thin.withdraw_frozen(tasks, available, ledger, deadline)
    assert [call.args for call in ledger.calls] == [grade("t1"), grade("t2")]
    assert [(call.operation, call.deadline) for call in ledger.calls] == [("mutate", deadline), ("mutate", deadline)]
    assert lines == ["checked frozen enhancement planning for t1", "checked frozen enhancement planning for t2"]


@pytest.mark.feature("swarm-unfrozen-task-grading")
@pytest.mark.parametrize(
    "tasks",
    [
        [work("t1"), planner("t1", out_of_scope=True)],
        [work("t1"), planner("t1", done=True)],
        [work("t1"), planner("t1", state="done")],
        [work("t1", done=True), planner("t1")],
        [work("t1", state="done"), planner("t1")],
        [work("t4"), planner("t4")],
        [planner("t1")],
        [work("t1"), {"id": "other", "lane": "plan", "state": "open"}],
    ],
)
def test_no_grade_is_sent_without_live_planning_on_a_frozen_target(tasks: list[dict[str, Any]]) -> None:
    ledger = FakeLedger()
    assert thin.withdraw_frozen(tasks, available, ledger, Deadline.after(5)) == []
    assert ledger.calls == []


@pytest.mark.feature("swarm-unfrozen-task-grading")
def test_a_refused_grade_is_reported_and_the_pass_goes_on() -> None:
    ledger = Refusing()
    tasks = [work("t1"), planner("t1"), work("t2"), planner("t2")]
    lines = thin.withdraw_frozen(tasks, available, ledger, Deadline.after(5))
    assert [call.args for call in ledger.calls] == [grade("t1"), grade("t2")]
    assert lines == [
        "refused frozen enhancement withdrawal for t1: stale",
        "refused frozen enhancement withdrawal for t2: stale",
    ]


@pytest.mark.feature("swarm-unfrozen-task-grading")
def test_an_expired_deadline_sends_no_grade() -> None:
    ledger = FakeLedger()
    assert thin.withdraw_frozen([work("t1"), planner("t1")], available, ledger, Deadline.after(-1)) == []
    assert ledger.calls == []


@pytest.mark.feature("swarm-unfrozen-task-grading")
def test_one_pass_grades_at_most_fifty_frozen_targets_in_id_order() -> None:
    ids = [f"t{index:02d}" for index in range(51)]
    tasks = [row for task_id in ids for row in (work(task_id), planner(task_id))]
    ledger = FakeLedger()
    lines = thin.withdraw_frozen(tasks, lambda task: False, ledger, Deadline.after(5))
    assert [call.args for call in ledger.calls] == [grade(task_id) for task_id in ids[:50]]
    assert len(lines) == 50


def frozen_ledger(tasks: list[dict[str, Any]]) -> dict[str, Any]:
    freeze = {"id": "freeze-t1", "verb": "freeze", "target": "tasks/t1", "by": "operator", "at": 1, "reason": ""}
    return {"tasks": tasks, "phases": [], "plans": [], "slices": [], "freezes": [freeze]}


def run_pass(doc: dict[str, Any]) -> list[str]:
    values: dict[str, Any] = {"doc": doc, "tools": SimpleNamespace(ledger=FakeLedger()), "deadline": Deadline.after(5)}
    return thin._thin_task_pass(None, values.__getitem__)


@pytest.mark.feature("swarm-unfrozen-task-grading")
def test_the_pass_reports_frozen_withdrawals_before_generated_cleanup() -> None:
    tasks = [work("t1"), planner("t1"), work("t9", state="done"), planner("t9")]
    assert run_pass(frozen_ledger(tasks)) == [
        "checked frozen enhancement planning for t1",
        "scoped out enhance-t9: the target task is done",
    ]


@pytest.mark.feature("swarm-unfrozen-task-grading")
def test_the_pass_reads_the_tasks_of_the_view_it_holds() -> None:
    token = view.CURRENT.set(view.LedgerView(1, {"tasks": [work("t1"), planner("t1")]}))
    try:
        lines = run_pass(frozen_ledger([]))
    finally:
        view.CURRENT.reset(token)
    assert lines == ["checked frozen enhancement planning for t1"]
