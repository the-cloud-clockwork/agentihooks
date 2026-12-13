from copy import deepcopy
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
@pytest.mark.parametrize("relation", ["doc_items", "seams", "territory"])
def test_query_selects_repository_scoped_siblings(relation: str) -> None:
    rows = [row("lead", **{relation: ["scripts/swarm"]}), row("sibling", **{relation: ["scripts/swarm"]})]
    rows += [
        row("other", **{relation: ["elsewhere"]}),
        row("foreign", repository_ids=["github.com/other/r"], **{relation: ["scripts/swarm"]}),
    ]
    result = task_list.selecting(rows, {"siblings": "lead", "fields": "state"})
    assert {item["id"] for item in result["data"]} == {"lead", "sibling"}
    assert all(set(item) == {"id", "state"} for item in result["data"])


@pytest.mark.feature("delivery-sibling-query")
@pytest.mark.parametrize("state", ["open", "claimed", "parked", "pr", "blocked"])
def test_query_keeps_each_active_state_and_excludes_completed_work(state: str) -> None:
    rows = [
        row("lead", seams=["queue"]),
        row("active", seams=["queue"], state=state),
        row("done", seams=["queue"], state="done"),
    ]
    assert {item["id"] for item in task_list.selecting(rows, {"siblings": "lead"})["data"]} == {"lead", "active"}


@pytest.mark.feature("delivery-sibling-query")
def test_territory_nesting_matches_without_false_prefixes() -> None:
    rows = [
        row("lead", territory=["./scripts/swarm/"]),
        row("child", territory=["scripts/swarm/queue.py"]),
        row("prefix", territory=["scripts/swarmish"]),
    ]
    assert {item["id"] for item in task_list.selecting(rows, {"siblings": "lead"})["data"]} == {"lead", "child"}


@pytest.mark.feature("delivery-sibling-query")
def test_query_resolves_transitive_and_hidden_group_members() -> None:
    rows = [
        row("lead", doc_items=["item"]),
        row("member", doc_items=["item"], merged_into="owner"),
        row("owner", group_members=["member"], seams=["queue"]),
        row("late", seams=["queue"]),
    ]
    assert {item["id"] for item in task_list.selecting(rows, {"siblings": "lead"})["data"]} == {
        "lead",
        "member",
        "owner",
        "late",
    }


@pytest.mark.feature("delivery-sibling-query")
def test_query_does_not_infer_siblings_from_phase() -> None:
    rows = [row("lead", phase="same"), row("other", phase="same")]
    assert [item["id"] for item in task_list.selecting(rows, {"siblings": "lead"})["data"]] == ["lead"]


@pytest.mark.feature("delivery-sibling-query")
def test_unknown_repository_evidence_is_bounded_and_explicit() -> None:
    rows = [row("lead", seams=["queue"])]
    rows += [
        {"id": f"unknown{index}", "state": "open", "repository_ids": ["malformed"], "description": "x" * 10000}
        for index in range(500)
    ]
    result = task_list.selecting(rows, {"siblings": "lead", "fields": "state,seams,repository_ids"})
    assert len(result["data"]) == 2
    unknown = next(item for item in result["data"] if item["id"] != "lead")
    assert unknown["batching_unknown"] == 500
    assert "description" not in unknown


@pytest.mark.feature("delivery-sibling-query")
def test_missing_query_subject_is_refused() -> None:
    with pytest.raises(ValueError) as raised:
        task_list.selecting([row("other")], {"siblings": "missing"})
    assert raised.value.args == ("sibling query subject is absent or no longer active",)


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
def test_unknown_selected_members_keep_their_evidence_marker() -> None:
    rows = [row("owner", group_members=["lead"]), row("lead", seams=["queue"], group_members=["missing"])]
    result = task_list.selecting(rows, {"siblings": "lead", "fields": "state"})["data"]
    assert next(item for item in result if item["id"] == "lead")["batching_unknown"] == 1
    assert "batching_unknown" not in next(item for item in result if item["id"] == "owner")


@pytest.mark.feature("delivery-sibling-query")
def test_sibling_query_cannot_hide_work_with_other_filters() -> None:
    assert not task_list.selection("tasks", {"siblings": "lead", "states": "open"})
    assert not task_list.selection("tasks", {"siblings": "lead", "ids": "lead"})


@pytest.mark.feature("delivery-sibling-query")
def test_explicit_out_of_scope_and_closed_rows_are_excluded() -> None:
    rows = [
        row("lead", seams=["queue"]),
        row("closed", state="closed", seams=["queue"]),
        row("cancelled", state="cancelled", seams=["queue"]),
        row("outside", out_of_scope=True, seams=["queue"]),
    ]
    assert [item["id"] for item in task_list.selecting(rows, {"siblings": "lead"})["data"]] == ["lead"]


@pytest.mark.feature("delivery-sibling-query")
def test_repository_spelling_does_not_split_the_same_identity() -> None:
    rows = [row("lead", seams=["queue"]), row("same", repository_ids=["GitHub.com/O/R.git"], seams=["queue"])]
    assert {item["id"] for item in task_list.selecting(rows, {"siblings": "lead"})["data"]} == {"lead", "same"}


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
def test_shared_relation_read_preserves_input_scope_and_proof() -> None:
    rows = [
        row("lead", seams=["queue"], description="lead scope", proof={"command": "existing proof"}),
        row("member", seams=["queue"], description="member scope"),
        row("unrelated", seams=["other"]),
    ]
    before = deepcopy(rows)
    found = delivery_relations.select(rows, "lead")
    assert {item["id"] for item in found} == {"lead", "member"}
    assert next(item for item in found if item["id"] == "lead")["proof"] == {"command": "existing proof"}
    assert next(item for item in found if item["id"] == "member")["description"] == "member scope"
    assert rows == before


@pytest.mark.feature("delivery-sibling-query")
def test_live_territory_scope_needs_no_new_metadata() -> None:
    rows = [
        {"id": "lead", "state": "open", "repositories": ["/repos/r"], "territory": ["scripts/swarm"], "phase": "phase"},
        {
            "id": "sibling",
            "state": "pr",
            "repositories": ["/repos/r"],
            "territory": ["scripts/swarm/queue.py"],
            "phase": "phase",
        },
        {"id": "foreign", "state": "open", "repositories": ["/repos/other"], "territory": ["scripts/swarm"]},
        {"id": "phase-only", "state": "open", "repositories": ["/repos/r"], "phase": "phase"},
    ]
    result = delivery_relations.select(rows, "lead")
    assert {item["id"] for item in result} == {"lead", "sibling"}
    assert all(not item.get("batching_unknown") for item in result)


@pytest.mark.feature("delivery-sibling-query")
def test_live_plan_slices_match_only_their_own_plan() -> None:
    rows = [
        {"id": "lead", "state": "open", "plan_url": "https://github.com/o/r/issues/1", "plan_slice": "queue"},
        {"id": "sibling", "state": "claimed", "plan_url": "https://github.com/o/r/issues/1", "plan_slice": "queue"},
        {"id": "other-plan", "state": "open", "plan_url": "https://github.com/o/r/issues/2", "plan_slice": "queue"},
        {"id": "other-slice", "state": "open", "plan_url": "https://github.com/o/r/issues/1", "plan_slice": "claim"},
    ]
    result = delivery_relations.select(rows, "lead")
    assert {item["id"] for item in result} == {"lead", "sibling"}
    assert all(not item.get("batching_unknown") for item in result)


@pytest.mark.feature("delivery-sibling-query")
def test_missing_live_scope_is_not_required_metadata() -> None:
    rows = [{"id": "lead", "state": "open"}, {"id": "other", "state": "claimed"}]
    assert delivery_relations.select(rows, "lead") == [rows[0]]


@pytest.mark.feature("delivery-sibling-query")
def test_territory_relations_stay_inside_declared_phase() -> None:
    rows = [
        row("lead", territory=["scripts/swarm"], phase="one"),
        row("same-phase", territory=["scripts/swarm/queue.py"], phase="one"),
        row("other-phase", territory=["scripts/swarm"], phase="two"),
        row("unphased", territory=["scripts/swarm"], phase=""),
    ]
    assert {item["id"] for item in delivery_relations.select(rows, "lead")} == {"lead", "same-phase"}
    assert delivery_relations.select(rows, "unphased") == [rows[3]]


@pytest.mark.feature("delivery-sibling-query")
def test_seam_relations_require_the_same_declared_phase() -> None:
    rows = [
        row("lead", seams=["queue"], phase="one"),
        row("same", seams=["queue"], phase="one"),
        row("other", seams=["queue"], phase="two"),
        row("missing", seams=["queue"], phase=""),
    ]
    assert {item["id"] for item in delivery_relations.select(rows, "lead")} == {"lead", "same"}
    assert {item["id"] for item in delivery_relations.select(rows, "missing")} == {"missing"}


@pytest.mark.feature("delivery-sibling-query")
def test_document_and_complete_plan_identity_cross_phase() -> None:
    rows = [
        row("lead", doc_items=["doc:item"], phase="one"),
        row("document", doc_items=["doc:item"], phase="two"),
        row("other", doc_items=["doc:other"], phase="two"),
    ]
    assert {item["id"] for item in delivery_relations.select(rows, "lead")} == {"lead", "document"}
    rows = [
        row("lead", plan_url="https://github.com/o/r/issues/1", plan_slice="queue", phase="one"),
        row("slice", plan_url="https://github.com/o/r/issues/1", plan_slice="queue", phase="two"),
        row("other", plan_url="https://github.com/o/r/issues/2", plan_slice="queue", phase="two"),
    ]
    assert {item["id"] for item in delivery_relations.select(rows, "lead")} == {"lead", "slice"}


@pytest.mark.feature("delivery-sibling-query")
@pytest.mark.parametrize("phase", ["phase", None])
def test_relation_index_normalizes_each_territory_once(monkeypatch: pytest.MonkeyPatch, phase: str | None) -> None:
    seen: list[str] = []
    original = delivery_relations.area

    def normalize(value: str) -> str:
        seen.append(value)
        return original(value)

    monkeypatch.setattr(delivery_relations, "area", normalize)
    rows = [row("first", territory=["scripts/swarm"], phase=phase), row("other", territory=["hooks"], phase=phase)]
    delivery_relations.index(rows)
    assert seen == ["scripts/swarm", "hooks"]


@pytest.mark.feature("delivery-sibling-query")
@pytest.mark.parametrize(
    ("left", "right"),
    [
        ({"doc_item": "item"}, {"doc_items": ["item"]}),
        ({"plan_url": "plan", "plan_slice": "part"}, {"slice": "plan#part"}),
        ({"slice": "local"}, {"slice": "local"}),
    ],
)
def test_legacy_and_structured_identity_share_one_delivery(left: dict[str, Any], right: dict[str, Any]) -> None:
    rows = [row("lead", **left), row("sibling", **right), row("other", doc_items=["different"])]
    assert {item["id"] for item in delivery_relations.select(rows, "lead")} == {"lead", "sibling"}


@pytest.mark.feature("delivery-sibling-query")
@pytest.mark.parametrize(("left", "right", "related"), [("/repo/", "/repo", True), ("/repoX", "/repo", False)])
def test_local_repository_paths_preserve_delivery_scope(left: str, right: str, related: bool) -> None:
    rows = [
        row("lead", repository_ids=[], repositories=[left], doc_items=["item"]),
        row("sibling", repository_ids=[], repositories=[right], doc_items=["item"]),
    ]
    assert {item["id"] for item in delivery_relations.select(rows, "lead")} == (
        {"lead", "sibling"} if related else {"lead"}
    )


@pytest.mark.feature("delivery-sibling-query")
@pytest.mark.parametrize("path", ["src ", "srcX"])
def test_legal_path_suffixes_do_not_join_unrelated_territory(path: str) -> None:
    rows = [row("lead", territory=[path]), row("other", territory=["src"])]
    assert delivery_relations.select(rows, "lead") == [rows[0]]


@pytest.mark.feature("delivery-sibling-query")
@pytest.mark.parametrize("field", ["repository_ids", "repositories"])
@pytest.mark.parametrize("invalid", ["", " ", 3])
def test_malformed_scope_lists_are_explicit_unknown_evidence(field: str, invalid: Any) -> None:
    rows = [row("lead", **{field: [invalid]}), row("other", **{field: [invalid]})]
    found = delivery_relations.select(rows, "lead")
    assert all(item.get("batching_unknown") == 1 for item in found)
    assert found[0]["id"] == "lead"


@pytest.mark.feature("delivery-sibling-query")
def test_unphased_scope_cannot_join_seams_or_territory() -> None:
    rows = [
        row("lead", phase=None, seams=["queue"], territory=["src"]),
        row("other", phase=None, seams=["queue"], territory=["src"]),
    ]
    assert delivery_relations.select(rows, "lead") == [rows[0]]


@pytest.mark.feature("delivery-sibling-query")
def test_merged_member_link_preserves_the_owner_without_reciprocal_metadata() -> None:
    rows = [row("lead", doc_items=["lead"]), row("member", merged_into="lead", doc_items=["member"])]
    assert {item["id"] for item in delivery_relations.select(rows, "lead")} == {"lead", "member"}
    assert {item["id"] for item in delivery_relations.select(rows, "member")} == {"lead", "member"}


@pytest.mark.feature("delivery-sibling-query")
def test_unknown_rows_keep_the_first_bounded_marker_in_source_order() -> None:
    rows = [row("lead"), row("first", repository_ids=["invalid"]), row("second", repository_ids=["invalid"])]
    assert delivery_relations.select(rows, "lead") == [rows[0], {"id": "first", "batching_unknown": 2}]


@pytest.mark.feature("delivery-sibling-query")
def test_missing_repository_scope_retains_matching_unknown_delivery() -> None:
    rows = [
        row("lead", repository_ids=[], doc_items=["item"]),
        row("unknown", repository_ids=["invalid"], doc_items=["item"]),
    ]
    assert delivery_relations.select(rows, "lead") == [rows[0], {**rows[1], "batching_unknown": 1}]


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


@pytest.mark.feature("delivery-sibling-query")
def test_child_territory_query_finds_its_parent_delivery() -> None:
    rows = [row("child", territory=["src/child"]), row("parent", territory=["src"])]
    assert {item["id"] for item in delivery_relations.select(rows, "child")} == {"child", "parent"}


@pytest.mark.feature("delivery-sibling-query")
@pytest.mark.parametrize("state", [None, "done", "closed", "cancelled"])
def test_missing_or_closed_subject_returns_a_client_error(state: str | None) -> None:
    from tests.swarm_ledger.test_api_services import SLUG, fake_services, served

    services = fake_services([])
    services.repository.current(SLUG).state["tasks"][:] = [] if state is None else [row("lead", state=state)]
    status, body = served(services, "GET", f"/api/v1/ledgers/{SLUG}/tasks?siblings=lead")

    assert status == 404
    assert body["error"]["code"] == "not_found"
    assert body["error"]["message"] == "sibling query subject is absent or no longer active"


@pytest.mark.feature("delivery-sibling-query")
@pytest.mark.parametrize("subject", ["structured", "legacy0"])
def test_mixed_repository_identities_return_bounded_unknown_evidence(subject: str) -> None:
    rows = [row("structured", doc_items=["item"])]
    rows.extend(
        row(f"legacy{number}", repository_ids=[], repositories=["/repos/r"], doc_items=["item"])
        for number in range(500)
    )
    result = task_list.selecting(rows, {"siblings": subject, "fields": "state"})["data"]

    if subject == "structured":
        assert result == [
            {"id": "structured", "state": "open"},
            {"id": "legacy0", "batching_unknown": 500},
        ]
    else:
        assert len(result) == 500
        assert all(item["batching_unknown"] == 1 for item in result)
        assert all(item["id"].startswith("legacy") for item in result)


@pytest.mark.feature("delivery-sibling-query")
def test_resolved_repository_identities_preserve_known_evidence() -> None:
    rows = [
        row("lead", repositories=["/repos/r"], doc_items=["item"]),
        row("sibling", doc_items=["item"]),
    ]

    result = task_list.selecting(rows, {"siblings": "lead", "fields": "state"})["data"]

    assert result == [
        {"id": "lead", "state": "open"},
        {"id": "sibling", "state": "open"},
    ]
