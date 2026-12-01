import gzip
import json
from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest

from scripts.swarm import claim_hold, freeze
from scripts.swarm_ledger import ledger_core, ledger_enhancement, ledger_freezes
from scripts.swarm_ledger.repository import hierarchy
from scripts.swarm_ledger.repository.live_rows import ancestry

CORPUS = Path(__file__).with_name("focus_cost_corpus.json.gz")


def ledger(size: int, plans: bool = True) -> dict[str, Any]:
    tasks: list[dict[str, Any]] = []
    for i in range(size):
        task: dict[str, Any] = {
            "id": f"t{i}",
            "title": f"Work item {i}",
            "lane": ("eng", "ci", "eng", "review")[i % 4],
            "kind": ("code", "research", "ops", "code", "ci")[i % 5],
            "phase": f"h{i % 12}",
            "state": "done" if i % 11 == 0 else "open",
        }
        if i % 3 == 0:
            task["slice"] = f"slices/s{i % 16}"
        if plans and i % 17 == 5:
            task["merged_into"] = f"t{(i * 7) % size}"
        if plans and i % 23 in (4, 9):
            task["frozen"] = i % 23 == 4
        tasks.append(task)
        if plans and i % 5 == 1:
            plan_state = "done" if i % 15 == 1 else "open"
            tasks.append(
                {
                    "id": f"enhance-t{i}",
                    "title": f"Plan work item {i}",
                    "lane": "plan",
                    "kind": "plan",
                    "phase": f"h{i % 12}",
                    "state": plan_state,
                    "enhances": f"t{i}",
                }
            )
    freezes = [row("freeze", f"tasks/t{i}") for i in range(0, size, 3)]
    freezes += [row("focus", f"tasks/t{i}") for i in range(2, size, 13)]
    freezes += [
        row("freeze", target) for target in ("phases/h1", "phases/h5", "slices/s2", "plans/P2", "kind:research")
    ]
    freezes += [row("focus", target) for target in ("phases/h5", "slices/s7", "lane:ci")]
    return {
        "plans": [{"id": f"P{i}", "title": f"Plan {i}"} for i in range(4)],
        "phases": [{"id": f"h{i}", "title": f"Phase {i}", "plan": f"plans/P{i % 4}"} for i in range(12)],
        "slices": [{"id": f"s{i}", "title": f"Slice {i}", "phase": f"phases/h{i % 12}"} for i in range(16)],
        "tasks": tasks,
        "freezes": freezes,
        "alerts": [],
    }


def row(verb: str, target: str) -> dict[str, Any]:
    return {"id": f"{verb}-{target}", "verb": verb, "target": target, "by": "master@f2e3d4-0001", "at": 1, "reason": ""}


def write(doc: dict[str, Any], verb: str, target: str, only: bool = False) -> ledger_core.Context:
    ctx = ledger_core.Context({"rev": 0, "stamps": {}, "members": {}}, 1, "freeze-reconcile-index")
    op: dict[str, Any] = {"op": "freeze_set" if verb else "freeze_clear", "id": "write", "target": target}
    if verb:
        op["verb"] = verb
    if only:
        op["only"] = True
    assert ledger_freezes.apply(doc, op, ctx) is True
    assert ctx.refused == []
    return ctx


def full_scan(doc: dict[str, Any], rows: list[dict[str, Any]]) -> set[str]:
    graph = hierarchy.project(doc)[0]
    return {task["id"] for task in doc["tasks"] if freeze.frozen(task, rows, ancestry(task, graph))}


def expected(base: dict[str, Any], after: list[dict[str, Any]]) -> tuple[set[str], set[str]]:
    before_set, after_set = full_scan(base, base["freezes"]), full_scan(base, after)
    withdrawn = {
        f"tasks/{task['id']}"
        for task in base["tasks"]
        if task.get("enhances") in after_set
        and not (task.get("done") or task.get("state") == "done" or task.get("out_of_scope"))
    }
    graded = {
        f"tasks/{task['id']}"
        for task in base["tasks"]
        if task["id"] in before_set - after_set and claim_hold.grading(task)
    }
    return withdrawn, graded


def outcome(ctx: ledger_core.Context) -> tuple[set[str], set[str]]:
    withdrawn = {event["target"] for event in ctx.events if event["kind"] == "enhancement withdrawn"}
    graded = {
        event["target"] for event in ctx.events if event["kind"] == "enhancement set" and event.get("text") == "needed"
    }
    return withdrawn, graded


WRITES = [
    (verb, target, False)
    for target in (
        "tasks/t0",
        "tasks/t1",
        "tasks/t3",
        "tasks/t6",
        "tasks/t15",
        "tasks/t28",
        "tasks/t42",
        "tasks/t61",
        "tasks/t97",
        "phases/h1",
        "phases/h5",
        "phases/h3",
        "slices/s2",
        "slices/s7",
        "slices/s4",
        "plans/P2",
        "plans/P1",
        "lane:ci",
        "lane:eng",
        "kind:research",
    )
    for verb in ("freeze", "focus", "")
] + [("focus", "tasks/t28", True), ("focus", "phases/h3", True), ("focus", "lane:eng", True)]


@pytest.mark.feature("ledger-freeze-reconcile-index")
def test_writes_on_a_ledger_with_many_freezes_withdraw_and_grade_the_full_scan_sets() -> None:
    base = ledger(240)
    totals = [0, 0]
    for verb, target, only in WRITES:
        doc = deepcopy(base)
        ctx = write(doc, verb, target, only)
        withdrawn, graded = expected(base, doc["freezes"])
        assert outcome(ctx) == (withdrawn, graded), (verb, target, only)
        totals[0] += len(withdrawn)
        totals[1] += len(graded)
    assert all(totals), totals


@pytest.mark.feature("ledger-freeze-reconcile-index")
def test_the_thawed_set_equals_the_full_scan_before_minus_after() -> None:
    base = ledger(240)
    index = ledger_enhancement.freeze_index(base)
    released = 0
    for verb, target, only in WRITES:
        doc = deepcopy(base)
        write(doc, verb, target, only)
        thawed = full_scan(base, base["freezes"]) - full_scan(base, doc["freezes"])
        assert ledger_enhancement.thawed({**base, "freezes": doc["freezes"]}, index) == thawed, (verb, target, only)
        released += len(thawed)
    assert released


@pytest.mark.feature("ledger-freeze-reconcile-index")
def test_writes_on_the_live_ledger_copy_grade_the_full_scan_sets() -> None:
    snapshot = json.loads(gzip.decompress(CORPUS.read_bytes()))
    rows = snapshot["freezes"]
    graph = hierarchy.project(snapshot)[0]
    targets = {r["target"] for r in rows}
    locked = {r["target"] for r in rows if r.get("locked")}
    thaws = [
        f"tasks/{t['id']}"
        for t in snapshot["tasks"]
        if claim_hold.grading(t)
        and f"tasks/{t['id']}" in targets - locked
        and not targets.intersection(ancestry(t, graph)[1:])
    ]
    phase_thaw = next(r["target"] for r in rows if r["target"].startswith("phases/") and r["target"] not in locked)
    phase = next(f"phases/{p['id']}" for p in snapshot["phases"] if f"phases/{p['id']}" not in targets)
    graded_total = 0
    for verb, target in (("", thaws[0]), ("", phase_thaw), ("focus", thaws[1]), ("freeze", phase)):
        doc = deepcopy(snapshot)
        ctx = write(doc, verb, target)
        withdrawn, graded = expected(snapshot, doc["freezes"])
        assert outcome(ctx) == (withdrawn, graded), (verb, target)
        graded_total += len(graded)
    assert graded_total


def frozen_checks(size: int, monkeypatch: pytest.MonkeyPatch) -> int:
    doc = ledger(size, plans=False)
    checks: list[str] = []
    real = freeze.frozen

    def counted(task: dict[str, Any], records: list[dict[str, Any]], chain: list[str]) -> bool:
        checks.append(task["id"])
        return real(task, records, chain)

    monkeypatch.setattr(freeze, "frozen", counted)
    write(doc, "freeze", "tasks/t1")
    monkeypatch.setattr(freeze, "frozen", real)
    return len(checks)


@pytest.mark.feature("ledger-freeze-reconcile-index")
def test_a_write_rechecks_only_tasks_under_the_targets_it_changed(monkeypatch: pytest.MonkeyPatch) -> None:
    assert frozen_checks(400, monkeypatch) == frozen_checks(40, monkeypatch)
