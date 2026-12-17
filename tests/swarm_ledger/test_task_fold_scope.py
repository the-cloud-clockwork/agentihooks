from pathlib import Path
from typing import Any

import pytest

from scripts.swarm import change_class
from scripts.swarm_ledger import ledger_core as core
from scripts.swarm_ledger import new_ledger
from tests.swarm_ledger import legacy_page

pytestmark = pytest.mark.unit

SLUG = "taskfold-2026-01-01"
MASTER = "master@abcdef-0001"
RELATED: dict[str, Any] = {"territory": ["scripts/swarm"], "repository_ids": ["github.com/o/r"]}
SPEC = " ".join(["The owner task changes the swarm ledger fold path"] * 6)
CONTRACT = {"must": "the fold refusal names the owner", "check": "the ledger refusal text", "judge": "the master"}
FOLD = (
    "{subject} is related to tasks/owner, which is claimed: add this scope to tasks/owner "
    "with an in scope comment instead of {verb}"
)


@pytest.fixture(autouse=True)
def ledger_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(core, "LEDGER_DIR", tmp_path)
    content = {"title": "Demo", "overview": "o", "sources": [], "phases": [{"title": "one", "description": "d"}]}
    html_path, _ = legacy_page.paths(SLUG, core)
    html_path.write_text(legacy_page.render(new_ledger.build_doc(content), SLUG, 8765), encoding="utf-8")
    core.sync(
        SLUG,
        ops=[
            _add_op("owner", "Owner task", n=0, lane="eng", phase="p1", description=SPEC, contract=CONTRACT, **RELATED)
        ],
    )


@pytest.fixture(autouse=True)
def delivery_recovered(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(change_class, "recovered", lambda *_args, **_kwargs: True)


def _add_op(task_id: str, title: str, n: int = 0, **fields: Any) -> dict[str, Any]:
    return {"op": "task_add", "id": f"add-{task_id}-{n}", "by": "swarm", "task": task_id, "title": title, **fields}


def add(task_id: str, n: int = 0, **fields: Any) -> tuple[dict[str, Any], list[str]]:
    fields.setdefault("phase", "p1")
    return core.sync(SLUG, ops=[_add_op(task_id, "x", n=n, **fields)])


def update(task_id: str, fields: dict[str, Any], by: str = "swarm", n: int = 0) -> tuple[dict[str, Any], list[str]]:
    op = {"op": "task_update", "id": f"u-{task_id}-{n}", "by": by, "item": f"tasks/{task_id}", "fields": fields}
    return core.sync(SLUG, ops=[op])


def split(task_id: str, halves: list[str], by: str = MASTER, n: int = 1) -> tuple[dict[str, Any], list[str]]:
    op = {"op": "task_split", "id": f"split-{n}", "by": by, "item": f"tasks/{task_id}", "halves": halves}
    return core.sync(SLUG, ops=[op])


def row(state: dict[str, Any], task_id: str) -> dict[str, Any]:
    return next(t for t in state["tasks"] if t["id"] == task_id)


def claim_owner() -> tuple[dict[str, Any], list[str]]:
    return update("owner", {"state": "claimed", "claimed_by": "engineer@abcdef-0001"})


@pytest.mark.feature("fold-scope-in-flight")
def test_a_related_task_add_is_refused_and_names_the_fold_target() -> None:
    state, rejected = claim_owner()
    assert rejected == []
    assert row(state, "owner")["state"] == "claimed"
    state, rejected = add("rival", lane="eng", **RELATED)
    assert rejected == ["add-rival-0"]
    assert state["_meta"]["warnings"] == [FOLD.format(subject="task rival", verb="a new task")]
    assert "rival" not in [t["id"] for t in state["tasks"]]


@pytest.mark.feature("fold-scope-in-flight")
def test_a_related_split_is_refused_and_names_the_fold_target() -> None:
    state, rejected = add("mine", lane="eng", territory=["scripts/other"], repository_ids=["github.com/o/other"])
    assert rejected == []
    assert "mine" in [t["id"] for t in state["tasks"]]
    state, rejected = claim_owner()
    assert rejected == []
    assert row(state, "owner")["state"] == "claimed"
    state, rejected = update("mine", RELATED)
    assert rejected == []
    state, rejected = split("mine", ["compatibility", "repair"])
    assert rejected == ["split-1"]
    assert "split" not in row(state, "mine")
    assert state["_meta"]["warnings"][-1] == FOLD.format(subject="tasks/mine", verb="a split")


@pytest.mark.feature("fold-scope-in-flight")
def test_an_unrelated_task_add_still_passes() -> None:
    state, rejected = add("lone", lane="eng", territory=["scripts/other"], repository_ids=["github.com/o/other"])
    assert rejected == []
    assert "lone" in [t["id"] for t in state["tasks"]]


@pytest.mark.feature("fold-scope-in-flight")
def test_an_unrelated_split_still_passes() -> None:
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
def test_review_plan_covers_job_and_critical_tasks_are_exempt_from_the_fold_check(fields: dict[str, Any]) -> None:
    state, rejected = claim_owner()
    assert rejected == []
    state, rejected = add("exempt", **{**RELATED, **fields})
    assert rejected == []
    assert "exempt" in [t["id"] for t in state["tasks"]]


@pytest.mark.feature("fold-scope-in-flight")
def test_a_split_of_a_critical_task_is_exempt_from_the_fold_check() -> None:
    state, rejected = claim_owner()
    assert rejected == []
    state, rejected = add("urgent", lane="eng", kind="code", critical=True, follow_up=True, **RELATED)
    assert rejected == []
    state, rejected = split("urgent", ["compatibility", "repair"])
    assert rejected == []
    assert row(state, "urgent")["split"] == ["compatibility", "repair"]
