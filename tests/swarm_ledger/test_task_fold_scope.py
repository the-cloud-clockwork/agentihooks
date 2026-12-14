from typing import Any

import pytest

from scripts.swarm_ledger import ledger_core as core
from scripts.swarm_ledger import new_ledger
from tests.swarm_ledger import legacy_page

pytestmark = pytest.mark.unit

SLUG = "taskfold-2026-01-01"
MASTER = "master@abcdef-0001"
RELATED: dict[str, Any] = {"territory": ["scripts/swarm"], "repository_ids": ["github.com/o/r"]}
FOLD = (
    "{subject} is related to tasks/owner, which is claimed: add this scope to tasks/owner "
    "with an in scope comment instead of {verb}"
)


@pytest.fixture(autouse=True)
def ledger_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "LEDGER_DIR", tmp_path)
    content = {"title": "Demo", "overview": "o", "sources": [], "phases": [{"title": "one", "description": "d"}]}
    html_path, _ = legacy_page.paths(SLUG, core)
    html_path.write_text(legacy_page.render(new_ledger.build_doc(content), SLUG, 8765), encoding="utf-8")
    core.sync(SLUG, ops=[_add_op("owner", "Owner task", n=0, lane="eng", phase="p1", **RELATED)])
    update("owner", {"state": "claimed", "claimed_by": "engineer@abcdef-0001"})


def _add_op(task_id, title, n=0, **fields):
    return {"op": "task_add", "id": f"add-{task_id}-{n}", "by": "swarm", "task": task_id, "title": title, **fields}


def add(task_id, n=0, **fields):
    fields.setdefault("phase", "p1")
    return core.sync(SLUG, ops=[_add_op(task_id, "x", n=n, **fields)])


def update(task_id, fields, by="swarm", n=0):
    op = {"op": "task_update", "id": f"u-{task_id}-{n}", "by": by, "item": f"tasks/{task_id}", "fields": fields}
    return core.sync(SLUG, ops=[op])


def split(task_id, halves, by=MASTER, n=1):
    op = {"op": "task_split", "id": f"split-{n}", "by": by, "item": f"tasks/{task_id}", "halves": halves}
    return core.sync(SLUG, ops=[op])


def row(state, task_id):
    return next(t for t in state["tasks"] if t["id"] == task_id)


@pytest.mark.feature("fold-scope-in-flight")
def test_a_related_task_add_is_refused_and_names_the_fold_target():
    state, rejected = add("rival", lane="eng", **RELATED)
    assert rejected == ["add-rival-0"]
    assert state["_meta"]["warnings"] == [FOLD.format(subject="task rival", verb="a new task")]
    assert "rival" not in [t["id"] for t in state["tasks"]]


@pytest.mark.feature("fold-scope-in-flight")
def test_a_related_split_is_refused_and_names_the_fold_target():
    add("mine", lane="eng", **RELATED)
    state, rejected = split("mine", ["compatibility", "repair"])
    assert rejected == ["split-1"]
    assert "split" not in row(state, "mine")
    assert state["_meta"]["warnings"][-1] == FOLD.format(subject="tasks/mine", verb="a split")


@pytest.mark.feature("fold-scope-in-flight")
def test_an_unrelated_task_add_still_passes():
    state, rejected = add("lone", lane="eng", territory=["scripts/other"], repository_ids=["github.com/o/other"])
    assert rejected == []
    assert "lone" in [t["id"] for t in state["tasks"]]


@pytest.mark.feature("fold-scope-in-flight")
def test_an_unrelated_split_still_passes():
    add("alone", lane="eng", territory=["scripts/other"], repository_ids=["github.com/o/other"])
    state, rejected = split("alone", ["compatibility", "repair"])
    assert rejected == []
    assert row(state, "alone")["split"] == ["compatibility", "repair"]


@pytest.mark.parametrize(
    "fields",
    [
        {"lane": "review", "kind": "review"},
        {"lane": "plan", "kind": "plan"},
        {"lane": "eng", "kind": "ci", "covers_job": "unit"},
        {"lane": "eng", "kind": "code", "critical": True, "follow_up": True},
    ],
    ids=["review-lane", "plan-lane", "covers-job", "critical"],
)
@pytest.mark.feature("fold-scope-in-flight")
def test_review_plan_covers_job_and_critical_tasks_are_exempt_from_the_fold_check(fields):
    state, rejected = add("exempt", **{**RELATED, **fields})
    assert rejected == []
    assert "exempt" in [t["id"] for t in state["tasks"]]


@pytest.mark.feature("fold-scope-in-flight")
def test_a_split_of_a_critical_task_is_exempt_from_the_fold_check():
    add("urgent", lane="eng", kind="code", critical=True, follow_up=True, **RELATED)
    state, rejected = split("urgent", ["compatibility", "repair"])
    assert rejected == []
    assert row(state, "urgent")["split"] == ["compatibility", "repair"]
