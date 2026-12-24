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
SPEC = " ".join(["The owner task changes the swarm ledger filing path"] * 6)
CONTRACT = {"must": "related work is filed", "check": "the ledger row", "judge": "the master"}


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


@pytest.mark.feature("swarm-related-work-unheld")
def test_a_task_related_to_one_in_flight_is_filed() -> None:
    state, rejected = claim_owner()
    assert rejected == []
    assert row(state, "owner")["state"] == "claimed"
    state, rejected = add("rival", lane="eng", **RELATED)
    assert rejected == []
    assert row(state, "rival")["state"] == "open"


@pytest.mark.feature("swarm-related-work-unheld")
def test_a_task_related_to_one_in_flight_is_split() -> None:
    state, rejected = add("mine", lane="eng", **RELATED)
    assert rejected == []
    state, rejected = claim_owner()
    assert rejected == []
    state, rejected = split("mine", ["compatibility", "repair"])
    assert rejected == []
    assert row(state, "mine")["split"] == ["compatibility", "repair"]
