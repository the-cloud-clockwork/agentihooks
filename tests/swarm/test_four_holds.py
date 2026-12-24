"""What may still hold a claim: an open dependency, a focus with the operator's hand or words, a fix waiting for its
receipt, a restricted feature and a phase out of scope. Every hold cut on his order leaves the task claimable."""

from types import SimpleNamespace
from typing import Any

import pytest

from scripts.swarm import change_class, claim_hold, readiness
from scripts.swarm_ledger import ledger_tasks
from scripts.swarm_ledger.repository import hierarchy

pytestmark = pytest.mark.unit

MASTER, ENGINEER, PLANNER = "master@a1b2c3-0001", "engineer@a1b2c3-0003", "planner@a1b2c3-0002"
WORDS = "map the doc to tasks"
ELSEWHERE = "a focus elsewhere holds it"


def task(task_id: str, **fields: Any) -> dict[str, Any]:
    return {"id": task_id, "title": f"title {task_id}", "phase": "p1", "state": "open", "lane": "eng", **fields}


def focus(target: str, **fields: Any) -> dict[str, Any]:
    return {"verb": "focus", "target": target, "by": MASTER, "at": 1, "reason": "", **fields}


def doc(*tasks: dict[str, Any], freezes: tuple[dict[str, Any], ...] = (), **first: Any) -> dict[str, Any]:
    phases = [
        {"id": "p1", "title": "build", "depends_on": [], **first},
        {"id": "p2", "title": "later", "depends_on": ["p1"]},
        {"id": "p3", "title": "dropped", "depends_on": [], "out_of_scope": True},
    ]
    return {"overview": "o", "tasks": list(tasks), "phases": phases, "freezes": list(freezes)}


def answers(found: dict[str, Any], task_id: str = "a") -> tuple[str, bool, bool]:
    """The hold text, the hold check and whether the task's lane may claim it, from the one ledger document."""
    rows = {row["id"]: row for row in found["tasks"]}
    graph = hierarchy.project(found)[0]
    view = readiness.Snapshot("sw", rows, found, graph, "", lambda _: False, lambda _: True)
    row = rows[task_id]
    return (
        claim_hold.hold(row, rows, found, graph, "", "sw"),
        claim_hold.holds(row, rows, found, graph, "", slug="sw"),
        readiness.claimable(row, row["lane"], view),
    )


@pytest.fixture(autouse=True)
def restricted(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(change_class, "recovered", lambda: False)


@pytest.mark.feature("swarm-claim-four-holds")
@pytest.mark.parametrize(
    ("found", "reason"),
    [
        (doc(task("a", depends_on=["b"]), task("b")), "it waits on task b"),
        (doc(task("a"), task("b"), freezes=(focus("tasks/b", quote=WORDS),)), ELSEWHERE),
        (doc(task("a"), task("b"), freezes=(focus("tasks/b", by="operator", locked=True),)), ELSEWHERE),
        (doc(task("a", awaiting="fresh", fresh_check="probe")), "probe"),
        (doc(task("a", change="feature", territory=["scripts/swarm/x.py"])), "it is a feature in the swarm"),
        (doc(task("a", phase="p3")), "its phase dropped is out of scope"),
    ],
    ids=["dependency", "his words", "his own hand", "fix receipt", "feature restriction", "phase out of scope"],
)
def test_each_hold_that_stays_names_its_reason(found: dict[str, Any], reason: str) -> None:
    text, held, claimable = answers(found)
    assert reason in text
    assert (held, claimable) == (True, False)


@pytest.mark.feature("swarm-claim-four-holds")
@pytest.mark.parametrize(
    "found",
    [
        doc(task("a"), freezes=({**focus("tasks/a", by="operator"), "verb": "freeze"},)),
        doc(task("a"), task("b"), freezes=(focus("tasks/b"),)),
        doc(task("a", phase="p2"), task("b")),
        doc(task("a"), planning="auto"),
        doc(task("a", lane="plan", kind="plan"), planning="auto", depends_on=["p2"]),
        doc(task("a", enhancement="needed")),
        doc(task("a", lane="plan", kind="plan", enhances="b"), task("b", state="done")),
        doc(task("a", awaiting="verify", contract={"after": "yes", "after_at": "99999999999999"})),
    ],
    ids=[
        "stored freeze",
        "focus without his words",
        "phase order",
        "plan before claim",
        "plan task of a waiting phase",
        "thin task",
        "settled enhancement",
        "post merge proof wait",
    ],
)
def test_a_task_a_cut_hold_stopped_is_claimable(found: dict[str, Any]) -> None:
    assert answers(found) == ("", False, True)


@pytest.mark.feature("swarm-claim-four-holds")
def test_an_ordered_focus_admits_the_work_under_a_focus_without_his_words() -> None:
    found = doc(task("a"), task("b"), task("c"), freezes=(focus("tasks/a"), focus("tasks/b", quote=WORDS)))
    assert answers(found, "a") == ("", False, True)
    assert answers(found, "b") == ("", False, True)
    assert answers(found, "c") == (ELSEWHERE, True, False)


@pytest.mark.feature("swarm-claim-four-holds")
def test_an_ordered_focus_with_no_open_work_holds_nothing_beside_another_focus() -> None:
    found = doc(
        task("a"), task("b", state="done"), task("c"), freezes=(focus("tasks/b", quote=WORDS), focus("tasks/c"))
    )
    assert answers(found) == ("", False, True)


@pytest.mark.feature("swarm-claim-four-holds")
@pytest.mark.parametrize(
    ("found", "by"),
    [
        (doc(task("a", description="Thin."), freezes=({**focus("tasks/a"), "verb": "freeze"},)), ENGINEER),
        (doc(task("a", description="Thin.", enhancement="needed")), ENGINEER),
        (doc(task("a", lane="plan", kind="plan", enhances="b"), task("b", state="done")), PLANNER),
    ],
    ids=["stored freeze", "thin", "settled enhancement"],
)
def test_the_ledger_accepts_the_claim_of_a_task_a_cut_hold_stopped(found: dict[str, Any], by: str) -> None:
    ctx: Any = SimpleNamespace(
        meta={}, refused=[], dirty=False, record=lambda *_, **__: None, stamp=lambda *_: None, slug="sw"
    )
    fields = {"state": "claimed", "claimed_by": by}
    op = {"op": "task_update", "id": "u1", "by": MASTER, "item": "tasks/a", "fields": fields}

    assert ledger_tasks._update(found, op, ctx) is True

    assert ctx.refused == []
    assert (found["tasks"][0]["state"], found["tasks"][0]["claimed_by"]) == ("claimed", by)
    assert [row["id"] for row in found["tasks"]] == (["a", "b"] if by == PLANNER else ["a"])
