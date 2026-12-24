from typing import Any

import pytest

from scripts.swarm import delivery_relations
from scripts.swarm_ledger import ledger_tasks
from scripts.swarm_ledger.api import schemas, task_list

FEATURE = "delivery-sibling-query"


def row(task_id: str, **fields: Any) -> dict[str, Any]:
    return {
        "id": task_id,
        "state": "open",
        "phase": "phase",
        "repository_ids": ["github.com/o/r"],
        "doc_items": [],
        "seams": [],
        "territory": [],
        **fields,
    }


@pytest.mark.feature("delivery-sibling-query")
def test_the_sibling_query_of_an_earlier_release_answers_the_task_alone() -> None:
    rows = [
        row("lead", doc_items=["item"], seams=["queue"], territory=["scripts/swarm"]),
        row("related", doc_items=["item"], seams=["queue"], territory=["scripts/swarm"], state="pr"),
        row("member", merged_into="lead"),
    ]
    result = task_list.selecting(rows, {"siblings": "lead", "fields": "state"})
    assert result["data"] == [{"id": "lead", "state": "open"}]
    assert task_list.selecting(rows, {"siblings": "missing"})["data"] == []


@pytest.mark.feature("delivery-sibling-query")
def test_query_schema_accepts_only_a_bounded_subject() -> None:
    schemas.validate(schemas.PAGINATION, {"siblings": "lead", "fields": "state"})
    assert task_list.selection("tasks", {"siblings": "lead"})
    assert task_list.selection("tasks", {"siblings": "lead", "fields": "state"})
    assert not task_list.selection("phases", {"siblings": "lead"})
    with pytest.raises(Exception):
        schemas.validate(schemas.PAGINATION, {"siblings": "x" * 201})


@pytest.mark.feature("delivery-sibling-query")
def test_task_update_preserves_structured_relation_and_file_evidence() -> None:
    ledger_tasks.check(
        {
            "op": "task_update",
            "id": "evidence",
            "by": "swarm",
            "item": "tasks/lead",
            "fields": {
                "repository_ids": ["github.com/o/r"],
                "seams": ["queue.operate"],
                "intended_files": ["scripts/a.py"],
            },
        }
    )


@pytest.mark.feature("delivery-sibling-query")
@pytest.mark.parametrize(
    "fields",
    [
        {"repository_ids": ["https://user:password@github.com/o/r"]},
        {"repository_ids": ["o/r"]},
        {"intended_files": ["../outside.py"]},
        {"intended_files": ["/outside.py"]},
        {"intended_files": ["."]},
    ],
)
def test_invalid_batching_evidence_is_rejected(fields: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        ledger_tasks.check_lists(fields)


@pytest.mark.feature("delivery-sibling-query")
def test_sibling_query_cannot_hide_work_with_other_filters() -> None:
    assert not task_list.selection("tasks", {"siblings": "lead", "states": "open"})
    assert not task_list.selection("tasks", {"siblings": "lead", "ids": "lead"})


@pytest.mark.feature("delivery-sibling-query")
def test_api_task_creation_persists_relation_evidence(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm_ledger import ledger_core as core
    from scripts.swarm_ledger import new_ledger
    from tests.swarm_ledger import legacy_page

    monkeypatch.setattr(core, "LEDGER_DIR", tmp_path)
    monkeypatch.setitem(core.EXTENSION_OPS, "task_add", ledger_tasks)
    slug = "delivery-query-proof"
    content = {"title": "Proof", "overview": "o", "sources": [], "phases": []}
    path, _ = legacy_page.paths(slug, core)
    path.write_text(legacy_page.render(new_ledger.build_doc(content), slug, 8765), encoding="utf-8")
    evidence = {
        "repository_ids": ["github.com/o/r"],
        "doc_items": ["item"],
        "seams": ["queue"],
        "intended_files": ["scripts/a.py"],
    }
    op = {
        "op": "task_add",
        "id": "create",
        "by": "swarm",
        "task": "lead",
        "title": "Sibling query proof",
        "lane": "eng",
        **evidence,
    }
    schemas.validate(schemas.operation_schema("task_add"), op)
    core.check_op(op)
    _, rejected = core.sync(slug, ops=[op])
    assert rejected == []
    state, rejected = core.sync(slug)
    assert rejected == []
    saved = next(item for item in state["tasks"] if item["id"] == "lead")
    for key, value in evidence.items():
        assert saved[key] == value


@pytest.mark.feature("delivery-sibling-query")
@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"repository_ids": ["invalid"]}, "repository_ids must name a host, owner and repository without credentials"),
        ({"intended_files": ["../outside"]}, "intended_files must name relative files without parent traversal"),
    ],
)
def test_invalid_evidence_names_the_contract_to_repair(fields: dict[str, Any], message: str) -> None:
    with pytest.raises(ValueError) as raised:
        ledger_tasks.check_lists(fields)
    assert raised.value.args == (message,)


@pytest.mark.feature("delivery-sibling-query")
def test_omitted_optional_batching_fields_require_no_file_evidence() -> None:
    assert delivery_relations.validate({}) is None
