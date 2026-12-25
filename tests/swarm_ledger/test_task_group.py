from typing import Any

import pytest

from scripts.swarm_ledger import ledger, ledger_groups, ledger_tasks, new_ledger
from scripts.swarm_ledger import ledger_core as core
from scripts.swarm_ledger.api import schemas
from scripts.swarm_ledger.storage import default as default_repository
from tests.swarm_ledger import legacy_page

repository: Any = default_repository()

SLUG = "taskgroup-2026-01-01"
MASTER = "master@abcdef-0001"
ENGINEER = "engineer@abcdef-0002"
PLANNER = "planner@abcdef-0003"
DISPATCHER = "dispatcher@abcdef-0005"


@pytest.fixture(autouse=True)
def ledger_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "LEDGER_DIR", tmp_path)
    monkeypatch.setitem(core.EXTENSION_OPS, "task_add", ledger_tasks)
    monkeypatch.setitem(core.EXTENSION_OPS, "task_update", ledger_tasks)
    monkeypatch.setitem(core.EXTENSION_OPS, "task_group", ledger_groups)
    content = {"title": "Demo", "overview": "o", "sources": [], "phases": [{"title": "one", "description": "d"}]}
    html_path, _ = legacy_page.paths(SLUG, core)
    html_path.write_text(legacy_page.render(new_ledger.build_doc(content), SLUG, 8765), encoding="utf-8")
    ops = [
        {"op": "task_add", "id": f"seed-{n}", "by": "swarm", "task": f"t{n}", "title": f"task {n}", "lane": "eng"}
        for n in range(1, 8)
    ]
    core.sync(SLUG, ops=ops)


def group(lead: str, members: list[str]) -> None:
    """Store a group the way a tick of an earlier release left it."""
    doc = repository.bound(core).export_document(SLUG)
    for row in doc["tasks"]:
        if row["id"] == lead:
            row["group_members"] = list(members)
        elif row["id"] in members:
            row["merged_into"] = lead
    repository.bound(core).import_document(SLUG, doc, replace=True)


def rows(state):
    return {t["id"]: t for t in state["tasks"]}


@pytest.mark.feature("swarm-groups-only-released")
@pytest.mark.parametrize("by", ["swarm", MASTER, DISPATCHER, ENGINEER])
@pytest.mark.parametrize("guards", [{}, {"if_match": {"t1": {}, "t2": {}}, "transfers": {}}])
def test_a_group_sent_by_an_earlier_release_is_refused_and_the_rest_of_its_batch_lands(
    by: str, guards: dict[str, object]
) -> None:
    sent = {"op": "task_group", "id": "group-1", "by": by, "item": "tasks/t1", "members": ["t2"], **guards}
    beside = {"op": "task_update", "id": "size", "by": "swarm", "item": "tasks/t3", "fields": {"difficulty": "S"}}
    core.check_op(sent)
    state, rejected = core.sync(SLUG, ops=[sent, beside])
    found = rows(state)
    assert rejected == ["group-1"]
    assert state["_meta"]["warnings"][-1] == "task_group refused: the ledger groups no tasks"
    assert "group_members" not in found["t1"] and "merged_into" not in found["t2"]
    assert found["t3"]["difficulty"] == "S"


@pytest.mark.feature("swarm-groups-only-released")
def test_the_core_and_the_server_schema_still_read_the_group_op() -> None:
    assert core.EXTENSION_OPS["task_group"] is ledger_groups
    op = {"op": "task_group", "id": "g", "by": "swarm", "item": "tasks/t1", "members": ["t2"]}
    assert schemas.mismatched_field(schemas.operation_schema("task_group"), op) is None


@pytest.mark.feature("swarm-groups-only-released")
@pytest.mark.parametrize("action", ["group", "merge"])
def test_the_task_command_takes_only_add_set_or_split(action: str) -> None:
    with pytest.raises(SystemExit):
        ledger.build_parser().parse_args(["--slug", SLUG, "--as", MASTER, "task", action, "t1", "t2"])


@pytest.mark.feature("swarm-groups-only-released")
def test_the_ledger_command_folds_nothing() -> None:
    with pytest.raises(SystemExit):
        ledger.build_parser().parse_args(["--slug", SLUG, "--as", MASTER, "fold", "candidates"])


def ungroup(lead, by="swarm", n=1):
    op = {"op": "task_ungroup", "id": f"ungroup-{n}", "by": by, "item": f"tasks/{lead}"}
    core.check_op(op)
    return core.sync(SLUG, ops=[op])


@pytest.fixture
def with_ungroup(monkeypatch):
    monkeypatch.setitem(core.EXTENSION_OPS, "task_ungroup", ledger_groups)


@pytest.mark.parametrize("by", [MASTER, DISPATCHER])
def test_ungroup_clears_the_lead_and_every_member_pointing_at_it(with_ungroup, by):
    group("t1", ["t2", "t3"])
    state, rejected = ungroup("t1", by=by)
    found = rows(state)
    assert rejected == []
    assert "group_members" not in found["t1"]
    assert "merged_into" not in found["t2"] and "merged_into" not in found["t3"]
    event = state["_meta"]["events"][-1]
    assert (event["by"], event["kind"], event["target"], event["text"]) == (by, "ungrouped", "tasks/t1", "t2, t3")
    stamps = state["_meta"]["stamps"]
    assert [stamps[f"tasks/{t}"]["by"] for t in ("t1/group_members", "t2/merged_into", "t3/merged_into")] == [by] * 3


def test_ungroup_skips_a_member_missing_from_the_ledger(with_ungroup):
    group("t1", ["t2"])
    doc = repository.bound(core).export_document(SLUG)
    next(t for t in doc["tasks"] if t["id"] == "t1")["group_members"].append("t9")
    repository.bound(core).import_document(SLUG, doc, replace=True)
    state, rejected = ungroup("t1")
    assert rejected == [] and "merged_into" not in rows(state)["t2"]
    assert state["_meta"]["events"][-1]["text"] == "t2"


def test_ungroup_leaves_a_member_that_points_at_another_lead(with_ungroup):
    group("t1", ["t2", "t3"])
    doc = repository.bound(core).export_document(SLUG)
    next(t for t in doc["tasks"] if t["id"] == "t3")["merged_into"] = "t4"
    repository.bound(core).import_document(SLUG, doc, replace=True)
    state, rejected = ungroup("t1")
    assert rejected == [] and rows(state)["t3"]["merged_into"] == "t4"
    assert state["_meta"]["events"][-1]["text"] == "t2"


def test_ungroup_of_a_task_without_a_group_changes_nothing(with_ungroup):
    state, rejected = ungroup("t1")
    assert rejected == ["ungroup-1"]
    assert state["_meta"]["warnings"][-1] == "tasks/t1 leads no group"
    state, rejected = ungroup("t9", n=2)
    assert rejected == ["ungroup-2"]


def guarded_ungroup(lead: str, members: list[str], n: int = 1) -> tuple[dict, list]:
    op = {
        "op": "task_ungroup",
        "id": f"ungroup-{n}",
        "by": "swarm",
        "item": f"tasks/{lead}",
        "if_match": {"group_members": members},
    }
    core.check_op(op)
    return core.sync(SLUG, ops=[op])


def test_ungroup_releases_while_the_lead_holds_the_members_it_expects(with_ungroup: None) -> None:
    group("t1", ["t2", "t3"])
    state, rejected = guarded_ungroup("t1", ["t2", "t3"])
    assert rejected == []
    assert "group_members" not in rows(state)["t1"] and "merged_into" not in rows(state)["t2"]


def test_ungroup_refuses_after_a_concurrent_regroup_moved_the_members(with_ungroup: None) -> None:
    group("t1", ["t2", "t3"])
    state, rejected = guarded_ungroup("t1", ["t2"])
    assert rejected == ["ungroup-1"]
    assert state["_meta"]["warnings"][-1] == "tasks/t1 changed its group members"
    assert rows(state)["t1"]["group_members"] == ["t2", "t3"] and rows(state)["t3"]["merged_into"] == "t1"


@pytest.mark.parametrize(
    "if_match", [{"group_members": "t2"}, {"group_members": ["bad id"]}, {"claimed_by": "x"}, ["t2"]]
)
def test_a_malformed_ungroup_guard_is_refused(if_match: object) -> None:
    op = {"op": "task_ungroup", "id": "u", "by": "swarm", "item": "tasks/t1", "if_match": if_match}
    with pytest.raises(ValueError) as refused:
        core.check_op(op)
    assert str(refused.value) == "task_ungroup if_match holds only group_members, a list of task ids"


@pytest.mark.parametrize(("by", "lane"), [(ENGINEER, "eng"), (PLANNER, "plan")])
def test_a_lane_agent_cannot_ungroup_tasks(with_ungroup, by, lane):
    group("t1", ["t2"])
    state, rejected = ungroup("t1", by=by)
    assert rejected == ["ungroup-1"]
    assert state["_meta"]["warnings"][-1] == f"{by} works in the {lane} lane and cannot release a task group"
    assert rows(state)["t2"]["merged_into"] == "t1"


@pytest.mark.parametrize(
    "op",
    [
        {"op": "task_ungroup", "id": "u", "by": "swarm", "item": "phases/p1"},
        {"op": "task_ungroup", "id": "u", "by": "operator", "item": "tasks/t1"},
        {"op": "task_ungroup", "id": "u", "item": "tasks/t1"},
        {"op": "task_ungroup", "id": "u", "by": "swarm", "item": "tasks/t1", "members": ["t2"]},
    ],
)
def test_a_malformed_ungroup_op_is_refused(op):
    with pytest.raises(ValueError):
        core.check_op(op)


def test_the_ungroup_refusal_names_its_shape():
    with pytest.raises(ValueError) as refused:
        core.check_op({"op": "task_ungroup", "id": "u", "by": "swarm", "item": "tasks/t1", "members": ["t2"]})
    assert str(refused.value) == "task_ungroup takes only an id, by, an item tasks/<lead id> and an if_match"


def test_the_core_and_the_server_schema_know_the_ungroup_op():
    assert core.EXTENSION_OPS["task_ungroup"] is ledger_groups
    assert ledger_groups.OPS == ("task_group", "task_ungroup")
    schema = schemas.operation_schema("task_ungroup")
    op = {"op": "task_ungroup", "id": "u", "by": "swarm", "item": "tasks/t1"}
    assert schemas.mismatched_field(schema, op) is None
    assert schemas.mismatched_field(schema, {**op, "if_match": {"group_members": ["t2"]}}) is None
