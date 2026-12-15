import copy
import itertools
import time
from dataclasses import asdict
from types import SimpleNamespace
from typing import Any

import pytest

from hooks.context import operator_words
from scripts import ttl
from scripts.swarm import troubleshooting_crew
from scripts.swarm.freeze import held
from scripts.swarm_ledger import ledger_core as core
from scripts.swarm_ledger import ledger_enhancement, ledger_freezes, ledger_relay, ledger_tasks, new_ledger
from scripts.swarm_ledger.api import resources, schemas
from scripts.swarm_ledger.repository import rows
from scripts.swarm_ledger.repository.hierarchy import project
from tests.swarm_ledger import legacy_page

SLUG = "freeze-records"
IDS = itertools.count()
MASTER, ENGINEER, STRANGER = "master@f2e3d4-0001", "engineer@f2e3d4-0002", "master@f2e3d4-0009"
DISPATCHER, CI, PLANNER = "dispatcher@f2e3d4-0003", "ci@f2e3d4-0004", "planner@f2e3d4-0005"
WORDS = "Freeze the swarm v2 plan while we ship the hierarchy"


@pytest.fixture(autouse=True)
def freeze_ledger(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "LEDGER_DIR", tmp_path)
    for name in ledger_tasks.OPS:
        monkeypatch.setitem(core.EXTENSION_OPS, name, ledger_tasks)
    monkeypatch.setattr(ledger_freezes, "autonomy", lambda slug: "delegate")
    content = {
        "title": "Freeze",
        "overview": "Intent",
        "sources": [],
        "phases": [{"title": "Build"}, {"title": "Deliver"}],
    }
    html, json_path = legacy_page.paths(SLUG, core)
    json_path.unlink(missing_ok=True)
    html.write_text(legacy_page.render(new_ledger.build_doc(content), SLUG, 8765))
    core.sync(SLUG)
    for kind, fields in (
        ("plan_add", {"plan": "a", "title": "Plan a"}),
        ("plan_add", {"plan": "b", "title": "Plan b"}),
        ("phase_update", {"item": "phases/p1", "fields": {"plan": "plans/a"}}),
        ("phase_update", {"item": "phases/p2", "fields": {"plan": "plans/b"}}),
        ("slice_add", {"phase": "phases/p1", "anchor": "first"}),
        ("task_add", {"task": "t1", "title": "Build it", "lane": "eng", "phase": "p1", "slice": "slices/a.first"}),
        ("task_add", {"task": "t2", "title": "Ship it", "lane": "ci", "phase": "p2"}),
    ):
        op = {"op": kind, "id": f"{kind}-{next(IDS)}", "by": "planner", **fields}
        core.check_op(op)
        assert core.sync(SLUG, ops=[op])[1] == []
    core.sync(SLUG, ops=[{"op": "join", "id": "j1", "by": MASTER, "role": "orchestrator"}])
    core.sync(SLUG, ops=[{"op": "join", "id": "j2", "by": ENGINEER}])


def write(operation: str, by: str | None = None, **fields: Any) -> tuple[dict[str, Any], list[str]]:
    op = {"op": operation, "id": f"{operation}-{next(IDS)}", **fields}
    if by is not None:
        op["by"] = by
    core.check_op(op)
    state, rejected = core.sync(SLUG, ops=[op])
    return state, rejected


def freeze(target, verb="freeze", by=None, **fields):
    return write("freeze_set", by=by, verb=verb, target=target, **fields)


def targets(state):
    return [(row["verb"], row["target"]) for row in state["freezes"]]


def event_of(state: dict[str, Any]) -> dict[str, Any]:
    event = next(
        row
        for row in reversed(state["_meta"]["events"])
        if row["kind"] in (*ledger_freezes.EVENTS.values(), "unfrozen")
    )
    return {key: value for key, value in event.items() if key not in ("rev", "at")}


def test_freezes_are_a_ledger_collection_with_verb_target_author_time_and_reason():
    assert "freezes" in rows.COLLECTIONS
    assert "freezes" in resources.COLLECTIONS
    state, rejected = freeze("plans/a", reason="Ship the hierarchy first")
    assert rejected == []
    row = state["freezes"][0]
    assert row == {
        "id": row["id"],
        "verb": "freeze",
        "target": "plans/a",
        "by": "operator",
        "at": row["at"],
        "reason": "Ship the hierarchy first",
        "ends_at": row["at"] + ledger_freezes.LIFETIME_MS,
        "locked": True,
    }
    assert row["at"] > 0
    assert event_of(state) == {
        "by": "operator",
        "kind": "frozen",
        "target": "plans/a",
        "id": row["id"],
        "reason": "Ship the hierarchy first",
    }
    assert state["_meta"]["stamps"]["freezes"]["by"] == "operator"
    state, _ = freeze("plans/b", verb="focus")
    focus = state["freezes"][1]
    assert focus == {
        "id": focus["id"],
        "verb": "focus",
        "target": "plans/b",
        "by": "operator",
        "at": focus["at"],
        "reason": "",
        "ends_at": focus["at"] + ledger_freezes.LIFETIME_MS,
        "locked": True,
    }
    assert event_of(state) == {
        "by": "operator",
        "kind": "focused",
        "target": "plans/b",
        "id": focus["id"],
        "reason": "",
    }
    assert targets(state) == [("freeze", "plans/a"), ("focus", "plans/b")]


def test_an_operator_quote_is_kept_on_the_record():
    state, rejected = freeze("phases/p2", quote="hold ship")
    assert rejected == []
    assert state["freezes"][0]["quote"] == "hold ship"


def test_setting_the_same_verb_on_the_same_target_twice_keeps_one_record():
    freeze("phases/p1")
    state, rejected = freeze("phases/p1")
    assert rejected == []
    assert targets(state) == [("freeze", "phases/p1")]


def test_lane_and_kind_selectors_are_targets():
    freeze("lane:ci")
    state, rejected = freeze("kind:research", verb="focus")
    assert rejected == []
    assert targets(state) == [("freeze", "lane:ci"), ("focus", "kind:research")]


@pytest.mark.parametrize(
    "op, message",
    [
        ({"verb": "hold", "target": "plans/a"}, "freeze_set needs verb freeze or focus"),
        ({"verb": "freeze", "target": "plan a"}, "a freeze target is a plan, phase, slice or task address"),
        ({"verb": "freeze", "target": "lane:night"}, "a freeze target is a plan, phase, slice or task address"),
        ({"verb": "freeze", "target": "kind:chore"}, "a freeze target is a plan, phase, slice or task address"),
        ({"verb": "freeze", "target": "plans/a", "reason": 3}, "reason and quote must be text"),
        (
            {"verb": "freeze", "target": "plans/a", "extra": 1},
            "freeze_set takes only verb target reason quote position only lock ttl_ms",
        ),
        ({"verb": "freeze", "target": "plans/a", "ttl_ms": 0}, "ttl_ms is a positive count of milliseconds"),
        ({"verb": "freeze", "target": "plans/a", "ttl_ms": "2d"}, "ttl_ms is a positive count of milliseconds"),
        ({"verb": "freeze", "target": "lane:ci:x"}, "a freeze target is a plan, phase, slice or task address"),
        ({"verb": "freeze", "target": "plans/a", "by": "operator"}, "invalid freeze author"),
        ({"verb": "freeze", "target": "plans/a", "by": "1bad"}, "invalid freeze author"),
        ({"verb": "freeze", "target": "plans/a", "by": 7}, "invalid freeze author"),
        ({"verb": "freeze", "target": "plans/a", "quote": 3}, "reason and quote must be text"),
        ({"verb": "freeze", "target": "plans/a", "quote": "q" * 2001}, "reason and quote must be text"),
        ({"verb": "freeze", "target": "plans/a", "reason": "r" * 2001}, "reason and quote must be text"),
    ],
)
def test_a_malformed_freeze_is_refused_at_check(op, message):
    with pytest.raises(ValueError) as raised:
        core.check_op({"op": "freeze_set", "id": "f", **op})
    assert str(raised.value) == message


def test_reason_and_quote_may_reach_the_text_limit():
    text = "x" * ledger_freezes.MAX_TEXT
    core.check_op({"op": "freeze_set", "id": "f", "verb": "freeze", "target": "plans/a", "reason": text, "quote": text})


def test_a_freeze_on_a_node_the_ledger_lacks_is_rejected():
    state, rejected = freeze("phases/p9")
    assert rejected and state["freezes"] == []


def test_unfreezing_a_plan_clears_only_the_records_on_that_plan():
    for target in ("plans/a", "phases/p1", "slices/a.first", "tasks/t1", "phases/p2", "tasks/t2", "lane:ci"):
        freeze(target)
    state, rejected = write("freeze_clear", target="plans/a", reason="hierarchy shipped")
    assert rejected == []
    assert targets(state) == [
        ("freeze", "phases/p1"),
        ("freeze", "slices/a.first"),
        ("freeze", "tasks/t1"),
        ("freeze", "phases/p2"),
        ("freeze", "tasks/t2"),
        ("freeze", "lane:ci"),
    ]
    assert event_of(state) == {
        "by": "operator",
        "kind": "unfrozen",
        "target": "plans/a",
        "id": state["_meta"]["events"][-1]["id"],
        "cleared": ["plans/a"],
        "reason": "hierarchy shipped",
    }
    assert state["_meta"]["events"][-1]["id"].startswith("freeze_clear-")
    stamp = state["_meta"]["stamps"]["freezes"]
    assert (stamp["by"], stamp["rev"]) == ("operator", state["_meta"]["rev"])


def test_unfreezing_a_phase_keeps_the_freezes_on_its_slices_and_tasks():
    for target in ("phases/p1", "slices/a.first", "tasks/t1"):
        freeze(target)
    state, rejected = write("freeze_clear", target="phases/p1")
    assert rejected == []
    assert targets(state) == [("freeze", "slices/a.first"), ("freeze", "tasks/t1")]
    assert event_of(state)["cleared"] == ["phases/p1"]


def test_clearing_a_selector_removes_only_that_selector():
    freeze("lane:ci")
    freeze("kind:ci")
    state, rejected = write("freeze_clear", target="lane:ci")
    assert rejected == []
    assert targets(state) == [("freeze", "kind:ci")]
    assert event_of(state)["cleared"] == ["lane:ci"]
    assert event_of(state)["reason"] == ""


def test_clearing_a_target_without_records_changes_nothing():
    freeze("phases/p2")
    state, rejected = write("freeze_clear", target="phases/p1")
    assert rejected == []
    assert targets(state) == [("freeze", "phases/p2")]


def test_an_engineers_freeze_write_is_refused():
    state, rejected = freeze("plans/a", by=ENGINEER, quote=WORDS)
    assert rejected and state["freezes"] == []
    freeze("plans/a")
    state, rejected = write("freeze_clear", by=ENGINEER, target="plans/a")
    assert rejected and targets(state) == [("freeze", "plans/a")]


@pytest.mark.parametrize("verb", ["freeze", "focus"])
def test_refused_freeze_names_the_missing_orchestrator_role(verb):
    state, rejected = freeze("plans/a", verb=verb, by=ENGINEER)
    assert rejected
    assert any("not an orchestrator" in warning for warning in state["_meta"]["warnings"])


def test_a_masters_plain_join_preserves_its_orchestrator_role():
    before = core.sync(SLUG)[0]["_meta"]["members"][MASTER].copy()
    state, rejected = write("join", by=MASTER, role="member")
    assert not rejected
    member = state["_meta"]["members"][MASTER]
    assert member["role"] == "orchestrator"
    assert member["joined_at"] == before["joined_at"]
    assert member["claims"] == before["claims"]
    state, rejected = freeze("plans/a", verb="focus", by=MASTER)
    assert not rejected
    assert targets(state) == [("focus", "plans/a")]


def test_a_non_master_can_change_its_join_role():
    write("join", by=ENGINEER, role="orchestrator")
    state, rejected = write("join", by=ENGINEER, role="member")
    assert not rejected
    assert state["_meta"]["members"][ENGINEER]["role"] == "member"


def test_a_missing_freeze_target_names_the_reason():
    state, rejected = freeze("plans/missing", by=MASTER)
    assert rejected
    assert any("target plans/missing does not exist" in warning for warning in state["_meta"]["warnings"])


def test_dispatcher_refusal_names_the_required_autonomy(monkeypatch):
    monkeypatch.setattr(ledger_freezes, "resolve_name", lambda name: DISPATCHER)
    state, rejected = freeze("plans/a", by=DISPATCHER)
    assert rejected
    assert any("requires full autonomy" in warning for warning in state["_meta"]["warnings"])


@pytest.mark.parametrize("verb", ["freeze", "focus"])
def test_the_master_writes_freezes_without_a_quote_and_preserves_verified_words(verb):
    state, rejected = freeze("plans/a", verb=verb, by=MASTER, quote="freeze the swarm v2 plan")
    assert rejected == []
    assert [(row["verb"], row["by"]) for row in state["freezes"]] == [(verb, MASTER)]
    assert "quote" not in state["freezes"][0]
    state, rejected = write("freeze_clear", by=MASTER, target="plans/a")
    assert rejected == []
    assert state["freezes"] == []
    operator_words.record(MASTER, WORDS)
    state, rejected = freeze("plans/a", verb=verb, by=MASTER, quote="freeze the swarm v2 plan")
    assert rejected == []
    assert state["freezes"][0]["quote"] == "Freeze the swarm v2 plan"
    state, rejected = freeze("plans/b", verb=verb, by=MASTER)
    assert rejected == []
    assert targets(state) == [(verb, "plans/a"), (verb, "plans/b")]
    assert "quote" not in state["freezes"][1]
    operator_words.record(MASTER, "Clear plan a now please")
    state, rejected = write("freeze_clear", by=MASTER, target="plans/a", quote="clear plan a now")
    assert rejected == []
    assert targets(state) == [(verb, "plans/b")]
    assert event_of(state)["by"] == MASTER
    assert state["_meta"]["stamps"]["freezes"]["by"] == MASTER


@pytest.mark.parametrize("quote", ["Freeze", "Freeze the"])
@pytest.mark.parametrize("op", ["freeze_set", "freeze_clear"])
def test_short_recorded_quotes_do_not_block_master_freezes_or_become_operator_words(quote, op):
    operator_words.record(MASTER, "Freeze the plan")
    freeze("plans/a", by=MASTER)
    fields = {"verb": "focus"} if op == "freeze_set" else {}
    state, rejected = write(op, by=MASTER, target="plans/a", quote=quote, **fields)
    assert rejected == []
    if op == "freeze_set":
        assert targets(state) == [("focus", "plans/a")]
        assert state["freezes"][0]["by"] == MASTER
        assert "quote" not in state["freezes"][0]
    else:
        assert state["freezes"] == []
    assert event_of(state)["by"] == MASTER


def test_three_recorded_words_allow_master_freezes():
    operator_words.record(MASTER, "Freeze the plan")
    state, rejected = freeze("plans/a", by=MASTER, quote="freeze the plan")
    assert rejected == []
    assert state["freezes"][0]["quote"] == "Freeze the plan"
    operator_words.record(MASTER, "Clear the plan")
    state, rejected = write("freeze_clear", by=MASTER, target="plans/a", quote="clear the plan")
    assert rejected == []
    assert state["freezes"] == []


def test_an_author_who_never_joined_is_refused_without_error():
    operator_words.record(STRANGER, WORDS)
    state, rejected = freeze("plans/a", by=STRANGER, quote="freeze the swarm v2 plan")
    assert rejected and state["freezes"] == []


def test_the_dispatcher_writes_freezes_only_at_full_autonomy(monkeypatch):
    state, rejected = freeze("plans/a", by=DISPATCHER)
    assert rejected and state["freezes"] == []
    asked = []
    monkeypatch.setattr(ledger_freezes, "autonomy", lambda slug: asked.append(slug) or "full")
    state, rejected = freeze("plans/a", by=DISPATCHER)
    assert rejected == []
    row = state["freezes"][0]
    assert row == {
        "id": row["id"],
        "verb": "freeze",
        "target": "plans/a",
        "by": DISPATCHER,
        "at": row["at"],
        "reason": "",
        "ends_at": row["at"] + ledger_freezes.LIFETIME_MS,
    }
    assert asked == [SLUG]


def test_the_live_dispatcher_at_full_autonomy_freezes_focuses_and_unfreezes_under_its_name(monkeypatch):
    monkeypatch.setattr(ledger_freezes, "autonomy", lambda slug: "full")
    assert freeze("plans/a", by=DISPATCHER)[1] == []
    state, rejected = freeze("plans/b", verb="focus", by=DISPATCHER, reason="ship b")
    assert rejected == []
    assert [(row["verb"], row["target"], row["by"], row["reason"]) for row in state["freezes"]] == [
        ("freeze", "plans/a", DISPATCHER, ""),
        ("focus", "plans/b", DISPATCHER, "ship b"),
    ]
    state, rejected = write("freeze_clear", by=DISPATCHER, target="plans/a")
    assert rejected == []
    assert [row["target"] for row in state["freezes"]] == ["plans/b"]
    assert event_of(state)["by"] == DISPATCHER
    assert state["_meta"]["stamps"]["freezes"]["by"] == DISPATCHER


def stored_without_freezes():
    state = core.sync(SLUG)[0]
    meta = state.pop("_meta")
    del state["freezes"]
    return state, core.Context(meta, 1791605100000, SLUG)


@pytest.mark.parametrize("verb", ["freeze", "focus"])
def test_the_first_freeze_on_a_ledger_without_a_freezes_collection_creates_it(verb):
    state, ctx = stored_without_freezes()
    op = {"op": "freeze_set", "id": "first", "verb": verb, "target": "plans/a"}
    assert ledger_freezes.apply(state, op, ctx) is True
    assert state["freezes"] == [
        {
            "id": "first",
            "verb": verb,
            "target": "plans/a",
            "by": "operator",
            "at": 1791605100000,
            "reason": "",
            "ends_at": 1791605100000 + ledger_freezes.LIFETIME_MS,
            "locked": True,
        }
    ]


def test_the_server_path_stores_the_first_focus_on_a_ledger_saved_without_freezes():
    from scripts.swarm_ledger.storage import default as default_repository

    repository = default_repository()

    stored = repository.bound(core)
    state = stored.get_document(SLUG)
    del state["freezes"]
    stored.import_document(SLUG, state, replace=True)
    assert "freezes" not in stored.get_document(SLUG)
    state, rejected = freeze("plans/a", verb="focus")
    assert rejected == []
    assert [(row["verb"], row["target"], row["by"]) for row in state["freezes"]] == [("focus", "plans/a", "operator")]
    assert [(row["verb"], row["target"]) for row in stored.get_document(SLUG)["freezes"]] == [("focus", "plans/a")]


def test_an_unfreeze_on_a_ledger_without_freezes_or_tasks_clears_nothing():
    state, ctx = stored_without_freezes()
    del state["tasks"]
    assert ledger_freezes.apply(state, {"op": "freeze_clear", "id": "first", "target": "plans/a"}, ctx) is True
    assert ctx.events == []


def test_an_alias_is_judged_by_the_live_name_it_resolves_to(monkeypatch):
    aliases = {"retired-dispatcher": DISPATCHER, "retired-engineer": ENGINEER}
    monkeypatch.setattr(ledger_freezes, "resolve_name", lambda name: aliases.get(name, name))
    monkeypatch.setattr(ledger_freezes, "autonomy", lambda slug: "full")
    assert freeze("plans/a", by="retired-dispatcher")[1] == []
    state, rejected = freeze("plans/b", by="retired-engineer")
    assert [op.rsplit("-", 1)[0] for op in rejected] == ["freeze_set"]
    assert [(row["target"], row["by"]) for row in state["freezes"]] == [("plans/a", "retired-dispatcher")]


@pytest.mark.parametrize("autonomy", ["", "manual", "assist", "delegate"])
@pytest.mark.parametrize("verb", ["freeze", "focus", "unfreeze"])
def test_the_live_dispatcher_below_full_autonomy_writes_no_freeze(monkeypatch, autonomy, verb):
    freeze("plans/a")
    monkeypatch.setattr(ledger_freezes, "autonomy", lambda slug: autonomy)
    if verb == "unfreeze":
        state, rejected = write("freeze_clear", by=DISPATCHER, target="plans/a")
    else:
        state, rejected = freeze("plans/b", verb=verb, by=DISPATCHER)
    assert [op.rsplit("-", 1)[0] for op in rejected] == ["freeze_clear" if verb == "unfreeze" else "freeze_set"]
    assert [(row["target"], row["by"]) for row in state["freezes"]] == [("plans/a", "operator")]


@pytest.mark.parametrize("name", [ENGINEER, CI, PLANNER, STRANGER])
@pytest.mark.parametrize("verb", ["freeze", "focus", "unfreeze"])
def test_other_lanes_at_full_autonomy_write_no_freeze_without_the_operators_words(monkeypatch, name, verb):
    freeze("plans/a")
    monkeypatch.setattr(ledger_freezes, "autonomy", lambda slug: "full")
    if verb == "unfreeze":
        state, rejected = write("freeze_clear", by=name, target="plans/a")
    else:
        state, rejected = freeze("plans/b", verb=verb, by=name)
    assert [op.rsplit("-", 1)[0] for op in rejected] == ["freeze_clear" if verb == "unfreeze" else "freeze_set"]
    assert [(row["target"], row["by"]) for row in state["freezes"]] == [("plans/a", "operator")]


def test_lines_name_each_active_freeze_for_swarm_status():
    assert ledger_freezes.lines({}) == []
    freeze("plans/a", reason="Ship the hierarchy first")
    state, _ = freeze("lane:ci", verb="focus")
    for row, at in zip(state["freezes"], (0, 1791605100000)):
        row["at"] = at
    assert ledger_freezes.lines(state) == [
        "freeze  plans/a  by operator  at 1970-01-01T00:00Z  Ship the hierarchy first",
        "focus  lane:ci  by operator  at 2026-10-10T04:05Z",
    ]


def test_the_api_takes_freeze_ops_against_the_freezes_collection():
    ops = [
        {"op": "freeze_set", "id": "f1", "verb": "focus", "target": "plans/a", "reason": "r", "quote": "q"},
        {"op": "freeze_clear", "id": "f2", "by": MASTER, "target": "plans/a", "quote": "q"},
    ]
    assert schemas.check_operations({"operation_id": "o1", "ops": ops, "guards": {}}, core, ()) == ops
    assert [schemas.target(op) for op in ops] == ["freezes", "freezes"]


def test_the_api_stores_a_focus_posted_with_only_true() -> None:
    freeze("plans/b", verb="focus")
    ops = [{"op": "freeze_set", "id": "f3", "verb": "focus", "target": "plans/a", "only": True}]
    assert schemas.check_operations({"operation_id": "o2", "ops": ops, "guards": {}}, core, ()) == ops
    state, rejected = core.sync(SLUG, ops=ops)
    assert rejected == []
    assert targets(state) == [("focus", "plans/a")]


@pytest.mark.parametrize("position", ["top", "bottom"])
def test_the_api_accepts_a_focus_at_the_top_or_bottom(position: str) -> None:
    ops = [{"op": "freeze_set", "id": "f6", "verb": "focus", "target": "plans/a", "position": position}]
    assert schemas.check_operations({"operation_id": "o5", "ops": ops, "guards": {}}, core, ()) == ops


@pytest.mark.feature("swarm-operator-focus-hold")
def test_the_api_takes_a_lock_claim_of_on_or_off_only() -> None:
    ops = [{"op": "freeze_set", "id": "f7", "verb": "focus", "target": "plans/a", "lock": "on"}]
    assert schemas.check_operations({"operation_id": "o6", "ops": ops, "guards": {}}, core, ()) == ops
    ops = [{"op": "freeze_set", "id": "f8", "verb": "focus", "target": "plans/a", "lock": "maybe"}]
    with pytest.raises(schemas.APIError) as raised:
        schemas.check_operations({"operation_id": "o7", "ops": ops, "guards": {}}, core, ())
    assert raised.value.code == "schema_invalid"


def test_the_api_refuses_a_focus_position_outside_top_and_bottom() -> None:
    ops = [{"op": "freeze_set", "id": "f5", "verb": "focus", "target": "plans/a", "position": "middle"}]
    with pytest.raises(schemas.APIError) as raised:
        schemas.check_operations({"operation_id": "o4", "ops": ops, "guards": {}}, core, ())
    assert raised.value.code == "schema_invalid"


def test_the_api_refuses_a_non_boolean_only_flag() -> None:
    ops = [{"op": "freeze_set", "id": "f4", "verb": "focus", "target": "plans/a", "only": "yes"}]
    with pytest.raises(schemas.APIError) as raised:
        schemas.check_operations({"operation_id": "o3", "ops": ops, "guards": {}}, core, ())
    assert raised.value.code == "schema_invalid"


def grading_row(state: dict[str, Any], task_id: str = "t2") -> dict[str, Any]:
    return next(task for task in state["tasks"] if task["id"] == task_id)


@pytest.mark.feature("swarm-unfrozen-task-grading")
@pytest.mark.parametrize("target", ["tasks/t2", "phases/p2", "plans/b", "lane:ci", "kind:code"])
def test_effective_thaw_grades_before_exposing_thin_work(target: str) -> None:
    frozen, rejected = freeze(target, by=MASTER)
    assert rejected == []
    assert not grading_row(frozen).get("enhancement")
    assert not any(task.get("enhances") == "t2" for task in frozen["tasks"])
    thawed, rejected = write("freeze_clear", by=MASTER, target=target)
    assert rejected == []
    assert grading_row(thawed)["enhancement"] == "needed"
    assert ledger_enhancement.frozen(thawed, grading_row(thawed)) is False
    assert [task["id"] for task in thawed["tasks"] if task.get("enhances") == "t2"] == ["enhance-t2"]
    repeated, rejected = write("freeze_clear", by=MASTER, target=target)
    assert rejected == []
    assert [task["id"] for task in repeated["tasks"] if task.get("enhances") == "t2"] == ["enhance-t2"]


@pytest.mark.feature("swarm-unfrozen-task-grading")
def test_a_remaining_freeze_prevents_thaw_grading() -> None:
    freeze("phases/p2", by=MASTER)
    freeze("tasks/t2", by=MASTER)
    state, rejected = write("freeze_clear", by=MASTER, target="tasks/t2")
    assert rejected == []
    assert not grading_row(state).get("enhancement")
    assert not any(task.get("enhances") == "t2" for task in state["tasks"])


@pytest.mark.feature("swarm-unfrozen-task-grading")
def test_focus_that_effectively_thaws_work_commits_its_grade() -> None:
    freeze("phases/p2", by=MASTER)
    state, rejected = freeze("tasks/t2", verb="focus", by=MASTER)
    assert rejected == []
    assert grading_row(state)["enhancement"] == "needed"
    assert grading_row(state, "enhance-t2")["enhances"] == "t2"


@pytest.mark.feature("swarm-unfrozen-task-grading")
def test_direct_assignment_grades_current_thin_work_without_a_periodic_pass() -> None:
    state, rejected = write(
        "task_update", by="swarm", item="tasks/t2", fields={"state": "claimed", "claimed_by": ENGINEER}
    )
    assert rejected
    assert grading_row(state)["state"] == "open"
    assert not grading_row(state).get("claimed_by")
    assert grading_row(state)["enhancement"] == "needed"
    assert grading_row(state, "enhance-t2")["enhances"] == "t2"


@pytest.mark.feature("swarm-unfrozen-task-grading")
@pytest.mark.parametrize("plan_state", ["open", "claimed", "parked", "blocked"])
def test_freeze_withdraws_active_planning_and_thaw_reuses_its_identity(plan_state: str) -> None:
    _, rejected = write(
        "task_add",
        by="swarm",
        task="enhance-t2",
        title="Plan the work",
        lane="plan",
        kind="plan",
        phase="p2",
        enhances="t2",
        description="Preserve this planner work.",
    )
    assert rejected == []
    _, rejected = write(
        "task_update",
        by="swarm",
        item="tasks/enhance-t2",
        fields={"state": "open", "parked_on": ["t1"]} if plan_state == "parked" else {"state": plan_state},
    )
    assert rejected == []
    _, rejected = write("task_enhancement", by="swarm", item="tasks/t2", enhancement="needed")
    assert rejected == []
    frozen, rejected = freeze("tasks/t2", by=MASTER)
    assert rejected == []
    plan = grading_row(frozen, "enhance-t2")
    assert plan["out_of_scope"] is True
    assert plan["description"] == "Preserve this planner work."
    thawed, rejected = write("freeze_clear", by=MASTER, target="tasks/t2")
    assert rejected == []
    plan = grading_row(thawed, "enhance-t2")
    assert plan["out_of_scope"] is False
    assert plan["state"] == "open"
    assert [task["id"] for task in thawed["tasks"] if task.get("enhances") == "t2"] == ["enhance-t2"]


@pytest.mark.feature("swarm-unfrozen-task-grading")
def test_thaw_preserves_the_slice_exemption_and_unrelated_frozen_work() -> None:
    from tests.swarm_ledger.plan_slices import anchored

    anchored(SLUG, "first", core=core)
    _, rejected = write("task_update", by="swarm", item="tasks/t1", fields={"plan_slice": "first"})
    assert rejected == []
    freeze("tasks/t1", by=MASTER)
    freeze("tasks/t2", by=MASTER)
    state, rejected = write("freeze_clear", by=MASTER, target="tasks/t1")
    assert rejected == []
    assert all(not task.get("enhancement") for task in state["tasks"])
    assert not any(task.get("enhances") for task in state["tasks"])


@pytest.mark.feature("swarm-unfrozen-task-grading")
def test_a_refused_thaw_preserves_the_freeze_target_and_colliding_planner() -> None:
    _, rejected = write(
        "task_add",
        by="swarm",
        task="enhance-t2",
        title="Other planning",
        lane="plan",
        kind="plan",
        phase="p1",
        enhances="t1",
    )
    assert rejected == []
    frozen, rejected = freeze("tasks/t2", by=MASTER)
    assert rejected == []
    before = (list(frozen["freezes"]), dict(grading_row(frozen)), dict(grading_row(frozen, "enhance-t2")))
    refused, rejected = write("freeze_clear", by=MASTER, target="tasks/t2")
    assert rejected
    assert (refused["freezes"], grading_row(refused), grading_row(refused, "enhance-t2")) == before


def held_freeze(task_id: str) -> dict[str, Any]:
    return {"id": f"f-{task_id}", "verb": "freeze", "target": f"tasks/{task_id}", "by": "operator", "at": 1}


@pytest.mark.feature("swarm-unfrozen-task-grading")
def test_a_refused_thaw_restores_planning_it_withdrew_in_place() -> None:
    complete = "words " * 40 + "\nDone when the stored claim names its current agent."
    state: dict[str, Any] = {
        "tasks": [
            {"id": "t1", "lane": "eng", "state": "open", "description": "Thin."},
            {"id": "enhance-t1", "lane": "plan", "kind": "plan", "state": "open", "enhances": "t9"},
            {"id": "t3", "lane": "eng", "state": "open", "description": complete},
            {"id": "enhance-t3", "lane": "plan", "kind": "plan", "state": "claimed", "claimed_by": PLANNER},
        ],
        "freezes": [held_freeze("t1"), held_freeze("t3")],
        "phases": [],
        "plans": [],
        "slices": [],
        "alerts": [],
    }
    state["tasks"][3]["enhances"] = "t3"
    before = copy.deepcopy(state)
    ctx = core.Context({"rev": 1, "stamps": {}}, 1791605100000, SLUG)
    assert ledger_freezes.apply(state, {"op": "freeze_clear", "id": "thaw", "target": "tasks/t1"}, ctx) is False
    assert ctx.refused == ["enhancement identity for task t1 is already used"]
    assert state == before
    assert (ctx.events, ctx.stamps) == ([], {})


@pytest.mark.feature("swarm-unfrozen-task-grading")
@pytest.mark.parametrize("sufficient", [False, True])
def test_combined_specification_and_assignment_grades_the_proposed_text(sufficient: bool) -> None:
    full = "words " * 40 + "\nDone when the stored claim names its current agent."
    write("task_update", by="swarm", item="tasks/t2", fields={"description": "Thin." if sufficient else full})
    description = full if sufficient else "Thin."
    state, rejected = write(
        "task_update",
        by="swarm",
        item="tasks/t2",
        fields={"description": description, "state": "claimed", "claimed_by": ENGINEER},
    )
    target = grading_row(state)
    assert target["description"] == description
    if sufficient:
        assert rejected == []
        assert (target["state"], target["claimed_by"]) == ("claimed", ENGINEER)
        assert not target.get("enhancement")
    else:
        assert rejected
        assert target["state"] == "open"
        assert not target.get("claimed_by")
        assert target["enhancement"] == "needed"


@pytest.mark.feature("swarm-unfrozen-task-grading")
def test_existing_owner_updates_do_not_restart_thin_grading() -> None:
    complete = "word " * 40 + "\nProof: the stored outcome passes."
    state, rejected = write(
        "task_update",
        by="swarm",
        item="tasks/t2",
        fields={"description": complete, "state": "claimed", "claimed_by": ENGINEER},
    )
    assert rejected == []
    generation = grading_row(state).get("claim_generation", 0)
    state, rejected = write(
        "task_update",
        by="swarm",
        item="tasks/t2",
        fields={"description": "Thin again.", "claimed_by": ENGINEER},
    )
    assert rejected == []
    target = grading_row(state)
    assert target["description"] == "Thin again."
    assert target["claimed_by"] == ENGINEER
    assert target.get("claim_generation", 0) == generation
    assert not target.get("enhancement")
    assert not any(task.get("enhances") == "t2" for task in state["tasks"])


@pytest.mark.feature("swarm-unfrozen-task-grading")
@pytest.mark.parametrize("reason", ["planner frozen", "target out of scope"])
def test_authoritative_planner_assignment_rechecks_its_own_freeze_and_target_scope(reason: str) -> None:
    write(
        "task_add", by="swarm", task="enhance-t2", title="Planning", lane="plan", kind="plan", phase="p2", enhances="t2"
    )
    write("task_enhancement", by="swarm", item="tasks/t2", enhancement="needed")
    if reason == "planner frozen":
        freeze("tasks/enhance-t2", by=MASTER)
    else:
        write("set", by="swarm", path="tasks/t2/out_of_scope", value=True)
    state, rejected = write(
        "task_update",
        by="swarm",
        item="tasks/enhance-t2",
        fields={"state": "claimed", "claimed_by": ENGINEER},
    )
    assert rejected
    plan = grading_row(state, "enhance-t2")
    assert plan["state"] == "open"
    assert not plan.get("claimed_by")
    assert plan.get("claim_generation", 0) == 0


@pytest.mark.feature("swarm-operator-focus-sticks")
def test_an_operator_ordered_focus_survives_a_masters_unverified_only_focus():
    freeze("plans/a", verb="focus")
    state, rejected = freeze("plans/b", verb="focus", by=MASTER, only=True)
    assert rejected
    assert targets(state) == [("focus", "plans/a")]
    assert any("is operator ordered" in warning for warning in state["_meta"]["warnings"])


@pytest.mark.feature("swarm-operator-focus-sticks")
def test_an_operator_ordered_focus_is_displaced_by_a_masters_verified_only_focus():
    freeze("plans/a", verb="focus")
    operator_words.record(MASTER, WORDS)
    state, rejected = freeze("plans/b", verb="focus", by=MASTER, only=True, quote="freeze the swarm v2 plan")
    assert rejected == []
    assert targets(state) == [("focus", "plans/b")]


@pytest.mark.feature("swarm-operator-focus-sticks")
def test_an_operator_ordered_freeze_survives_a_masters_unverified_unfreeze():
    freeze("plans/a")
    state, rejected = write("freeze_clear", by=MASTER, target="plans/a")
    assert rejected
    assert targets(state) == [("freeze", "plans/a")]
    assert any("is operator ordered" in warning for warning in state["_meta"]["warnings"])


@pytest.mark.feature("swarm-operator-focus-sticks")
def test_an_operator_ordered_freeze_is_cleared_by_a_masters_verified_unfreeze():
    freeze("plans/a")
    operator_words.record(MASTER, WORDS)
    state, rejected = write("freeze_clear", by=MASTER, target="plans/a", quote="freeze the swarm v2 plan")
    assert rejected == []
    assert state["freezes"] == []


@pytest.mark.feature("swarm-operator-focus-sticks")
def test_unfreezing_an_operator_ordered_focus_needs_verified_words(monkeypatch):
    freeze("plans/a", verb="focus")
    state, rejected = write("freeze_clear", by=MASTER, target="plans/a")
    assert rejected
    assert any("focus plans/a is operator ordered" in warning for warning in state["_meta"]["warnings"])
    assert targets(state) == [("focus", "plans/a")]
    monkeypatch.setattr(ledger_freezes, "autonomy", lambda slug: "full")
    state, rejected = write("freeze_clear", by=DISPATCHER, target="plans/a")
    assert rejected
    assert any("focus plans/a is operator ordered" in warning for warning in state["_meta"]["warnings"])
    assert targets(state) == [("focus", "plans/a")]
    operator_words.record(MASTER, WORDS)
    state, rejected = write("freeze_clear", by=MASTER, target="plans/a", quote="freeze the swarm v2 plan")
    assert rejected == []
    assert state["freezes"] == []


@pytest.mark.feature("swarm-operator-focus-sticks")
def test_an_operator_ordered_focus_survives_a_masters_unverified_freeze_on_its_target():
    freeze("plans/a", verb="focus")
    state, rejected = freeze("plans/a", verb="freeze", by=MASTER)
    assert rejected
    assert targets(state) == [("focus", "plans/a")]


@pytest.mark.feature("swarm-operator-focus-sticks")
def test_the_operator_himself_always_displaces_or_clears_his_own_ordered_focus():
    freeze("plans/a", verb="focus")
    state, rejected = freeze("plans/b", verb="focus", only=True)
    assert rejected == []
    assert targets(state) == [("focus", "plans/b")]
    state, rejected = write("freeze_clear", target="plans/b")
    assert rejected == []
    assert state["freezes"] == []


@pytest.mark.feature("swarm-operator-focus-sticks")
def test_a_masters_unverified_focus_is_displaced_and_cleared_without_a_lock():
    freeze("plans/a", verb="focus", by=MASTER)
    state, rejected = freeze("plans/b", verb="focus", by=MASTER, only=True)
    assert rejected == []
    assert targets(state) == [("focus", "plans/b")]
    assert "locked" not in state["freezes"][0]
    state, rejected = write("freeze_clear", by=MASTER, target="plans/b")
    assert rejected == []
    assert state["freezes"] == []


@pytest.mark.feature("swarm-operator-focus-sticks")
def test_repositioning_an_operator_ordered_focus_keeps_its_lock():
    freeze("plans/a", verb="focus")
    state, rejected = freeze("plans/a", verb="focus", by=MASTER, position="top")
    assert rejected == []
    assert state["freezes"][0]["locked"] is True


@pytest.mark.feature("swarm-operator-focus-sticks")
def test_repositioning_an_operator_ordered_focus_never_re_authors_it():
    state, _ = freeze("plans/a", verb="focus", quote="freeze the swarm v2 plan", reason="his reason")
    before = state["freezes"][0]
    freeze("plans/b", verb="focus", by=MASTER)
    state, rejected = freeze("plans/a", verb="focus", by=MASTER, position="bottom", reason="not his words")
    assert rejected == []
    assert targets(state) == [("focus", "plans/b"), ("focus", "plans/a")]
    assert state["freezes"][1] == before


HIS_ORDER = "hold the hierarchy first"
LAUNCH_WORDS = "Launch the crew on the stalled launches now"
OVER_WORDS = "The crew is over, put my focus back"


def crew_writes(monkeypatch: pytest.MonkeyPatch, commands: list[list[str]]) -> dict[str, Any]:
    """Run the crew's freeze commands as the master through the swarm freeze command into this ledger, refusals
    failing the test, and return the ledger state after the last one."""
    from scripts.swarm import clearance, cli
    from scripts.swarm.ledger_client import LedgerClient

    states: list[dict[str, Any]] = []

    class Applied(LedgerClient):
        def __init__(self) -> None:
            pass

        def _call(self, slug: str, ops: list[dict[str, Any]] | None = None) -> dict[str, Any]:
            for op in ops or []:
                core.check_op(op)
            state, rejected = core.sync(SLUG, ops=ops)
            assert rejected == []
            states.append(state)
            return state

    monkeypatch.setattr(cli, "LedgerClient", Applied)
    monkeypatch.setattr(clearance, "freezer", lambda store, slug, who: MASTER)
    store: Any = SimpleNamespace(config=lambda slug: SimpleNamespace(autonomy="delegate"))
    parser = cli.build_parser()
    for command in commands:
        if command[3] in ("freeze", "focus", "unfreeze"):
            cli.cmd_freeze(store, parser.parse_args(command[2:]))
    return states[-1]


def crew_restored(monkeypatch: pytest.MonkeyPatch, earlier: list[dict[str, Any]]) -> dict[str, Any]:
    """Launch a crew focus over the earlier rows with his fresh words, then run the crew restore with new words."""
    operator_words.record(MASTER, LAUNCH_WORDS)
    state, rejected = freeze(
        "tasks/t1", verb="focus", by=MASTER, only=True, quote="launch the crew on the stalled launches"
    )
    assert rejected == [] and targets(state) == [("focus", "tasks/t1")]
    operator_words.record(MASTER, OVER_WORDS)
    crew = troubleshooting_crew.State(
        "crew-1", "p", asdict(troubleshooting_crew.Crew()), earlier_focus=earlier, scout_tasks=["t1"], launched=True
    )
    return crew_writes(monkeypatch, troubleshooting_crew.restore_commands(SLUG, crew, "the crew is over"))


@pytest.mark.feature("swarm-operator-focus-hold")
def test_a_master_holding_verified_words_cannot_store_the_operator_as_author_of_a_new_row() -> None:
    operator_words.record(MASTER, WORDS)
    op = {
        "op": "freeze_set",
        "id": "f10",
        "by": MASTER,
        "verb": "focus",
        "target": "plans/a",
        "quote": "freeze the swarm v2 plan",
        "as_by": "operator",
        "as_at": 1700000000000,
    }
    with pytest.raises(ValueError, match="^freeze_set takes only "):
        core.check_op(op)
    with pytest.raises(schemas.APIError) as raised:
        schemas.check_operations({"operation_id": "o10", "ops": [op], "guards": {}}, core, ())
    assert raised.value.code == "schema_invalid"
    state, rejected = core.sync(SLUG, ops=[op])
    assert rejected == []
    assert [(row["by"], row["at"] == 1700000000000) for row in state["freezes"]] == [(MASTER, False)]


@pytest.mark.feature("swarm-operator-focus-hold")
def test_crew_restore_through_the_freeze_path_keeps_his_locked_row_locked_with_his_words(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state, _ = freeze("plans/a", verb="focus", quote=HIS_ORDER)
    state = crew_restored(monkeypatch, [row for row in state["freezes"] if row["verb"] == "focus"])
    (row,) = [row for row in state["freezes"] if row["target"] == "plans/a"]
    assert row.get("locked") is True
    assert row.get("quote") == "The crew is over"
    assert row["by"] == MASTER


@pytest.mark.feature("swarm-operator-focus-hold")
def test_crew_restore_through_the_freeze_path_keeps_every_rows_lock_state(monkeypatch: pytest.MonkeyPatch) -> None:
    freeze("plans/a", verb="focus", quote=HIS_ORDER)
    state, _ = freeze("plans/b", verb="focus", by=MASTER)
    state = crew_restored(monkeypatch, [row for row in state["freezes"] if row["verb"] == "focus"])
    locks = [(row["target"], row.get("locked", False)) for row in state["freezes"]]
    assert locks == [("plans/a", True), ("plans/b", False)]
    assert "quote" not in state["freezes"][1]


@pytest.mark.feature("swarm-operator-focus-hold")
def test_a_lock_claim_without_verified_words_is_refused_and_writes_nothing() -> None:
    state, rejected = freeze("plans/a", verb="focus", by=MASTER, quote="not words he ever said", lock="on")
    assert rejected
    assert state["freezes"] == []
    assert any("needs his verified words" in warning for warning in state["_meta"]["warnings"])


@pytest.mark.feature("swarm-operator-focus-hold")
def test_a_lock_claim_off_writes_an_unlocked_row_even_with_his_words() -> None:
    operator_words.record(MASTER, WORDS)
    state, rejected = freeze("plans/a", verb="focus", by=MASTER, quote="freeze the swarm v2 plan", lock="off")
    assert rejected == []
    row = state["freezes"][0]
    assert (row["by"], "locked" in row, "quote" in row) == (MASTER, False, False)


@pytest.mark.parametrize("lock", ["yes", True, ""])
@pytest.mark.feature("swarm-operator-focus-hold")
def test_a_lock_claim_is_on_or_off(lock: object) -> None:
    with pytest.raises(ValueError, match="^lock is on or off$"):
        core.check_op({"op": "freeze_set", "id": "f", "verb": "focus", "target": "plans/a", "lock": lock})


@pytest.mark.feature("swarm-operator-focus-hold")
def test_a_masters_freeze_beneath_an_operator_ordered_focus_needs_his_words() -> None:
    freeze("plans/a", verb="focus")
    state, rejected = freeze("tasks/t1", verb="freeze", by=MASTER)
    assert rejected
    assert targets(state) == [("focus", "plans/a")]
    assert any("focus plans/a is operator ordered" in warning for warning in state["_meta"]["warnings"])
    state, rejected = freeze("tasks/t1", verb="focus", by=MASTER)
    assert rejected == []
    operator_words.record(MASTER, "Freeze the build task under plan a")
    state, rejected = freeze("tasks/t1", verb="freeze", by=MASTER, quote="freeze the build task")
    assert rejected == []
    assert targets(state) == [("focus", "plans/a"), ("freeze", "tasks/t1")]


@pytest.mark.feature("swarm-operator-focus-hold")
def test_words_recorded_before_an_operator_ordered_row_cannot_clear_it() -> None:
    operator_words.record(MASTER, WORDS, now=time.time() - 60)
    freeze("plans/a", verb="focus")
    state, rejected = write("freeze_clear", by=MASTER, target="plans/a", quote="freeze the swarm v2 plan")
    assert rejected
    assert targets(state) == [("focus", "plans/a")]
    state, rejected = freeze("plans/b", verb="focus", by=MASTER, only=True, quote="freeze the swarm v2 plan")
    assert rejected
    assert targets(state) == [("focus", "plans/a")]
    before = state["freezes"][0]
    state, rejected = freeze("plans/a", verb="focus", by=MASTER, position="top", quote="freeze the swarm v2 plan")
    assert rejected == []
    assert state["freezes"] == [before]


@pytest.mark.feature("swarm-operator-focus-hold")
def test_his_words_already_ordering_one_focus_cannot_clear_another() -> None:
    freeze("plans/a", verb="focus")
    operator_words.record(MASTER, "Focus plan b next while plan a waits")
    state, rejected = freeze("plans/b", verb="focus", by=MASTER, quote="focus plan b next")
    assert rejected == [] and state["freezes"][1]["locked"] is True
    for target in ("plans/a", "plans/b"):
        state, rejected = write("freeze_clear", by=MASTER, target=target, quote="focus plan b next")
        assert rejected
        assert targets(state) == [("focus", "plans/a"), ("focus", "plans/b")]


@pytest.mark.feature("swarm-operator-focus-hold")
def test_his_words_already_on_a_row_match_whatever_their_case() -> None:
    freeze("plans/a", verb="focus")
    freeze("plans/b", verb="focus", quote="Hold plan b for the release")
    operator_words.record(MASTER, "hold plan B for the release now")
    state, rejected = write("freeze_clear", by=MASTER, target="plans/a", quote="hold plan b for the release")
    assert rejected
    assert targets(state) == [("focus", "plans/a"), ("focus", "plans/b")]


@pytest.mark.feature("swarm-operator-focus-hold")
def test_a_span_of_another_rows_quote_counts_as_that_rows_order() -> None:
    freeze("plans/a", verb="focus")
    freeze("plans/b", verb="focus", quote="We need crons for enforcing the focus")
    operator_words.record(MASTER, "crons FOR  enforcing, keep that")
    state, rejected = write("freeze_clear", by=MASTER, target="plans/a", quote="crons for enforcing")
    assert rejected
    assert targets(state) == [("focus", "plans/a"), ("focus", "plans/b")]


@pytest.mark.feature("swarm-operator-focus-hold")
def test_the_window_after_his_row_is_read_on_one_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    operator_words.record(MASTER, WORDS, now=time.time() - 60)
    freeze("plans/a", verb="focus")
    later = time.time() + 3600
    monkeypatch.setattr(ledger_freezes, "time", SimpleNamespace(time=lambda: later))
    state, rejected = write("freeze_clear", by=MASTER, target="plans/a", quote="freeze the swarm v2 plan")
    assert rejected
    assert targets(state) == [("focus", "plans/a")]


@pytest.mark.parametrize("focus", ["lane:eng", "kind:code"])
@pytest.mark.feature("swarm-operator-focus-hold")
def test_a_masters_freeze_on_work_his_lane_or_kind_focus_selects_needs_his_words(focus: str) -> None:
    freeze(focus, verb="focus")
    for target in ("tasks/t1", "slices/a.first", "phases/p1", "plans/a"):
        state, rejected = freeze(target, verb="freeze", by=MASTER)
        assert rejected
        assert targets(state) == [("focus", focus)]
        assert any(f"focus {focus} is operator ordered" in warning for warning in state["_meta"]["warnings"])
    operator_words.record(MASTER, "Freeze that task for now please")
    state, rejected = freeze("tasks/t1", verb="freeze", by=MASTER, quote="freeze that task")
    assert rejected == []
    assert targets(state) == [("focus", focus), ("freeze", "tasks/t1")]


@pytest.mark.feature("swarm-operator-focus-hold")
def test_a_masters_freeze_on_work_outside_his_lane_focus_needs_no_words() -> None:
    freeze("lane:eng", verb="focus")
    for target in ("tasks/t2", "phases/p2"):
        state, rejected = freeze(target, verb="freeze", by=MASTER)
        assert rejected == []
    assert targets(state) == [("focus", "lane:eng"), ("freeze", "tasks/t2"), ("freeze", "phases/p2")]


@pytest.mark.feature("swarm-operator-focus-hold")
def test_a_longer_span_of_the_message_that_ordered_another_focus_cannot_clear_his_row() -> None:
    freeze("plans/a", verb="focus")
    operator_words.record(MASTER, "Focus plan b next while plan a waits")
    freeze("plans/b", verb="focus", by=MASTER, quote="focus plan b next")
    state, rejected = write("freeze_clear", by=MASTER, target="plans/a", quote="focus plan b next while plan a waits")
    assert rejected
    assert targets(state) == [("focus", "plans/a"), ("focus", "plans/b")]
    operator_words.record(MASTER, "Clear the focus on plan a now")
    state, rejected = write("freeze_clear", by=MASTER, target="plans/a", quote="clear the focus on plan a")
    assert rejected == []
    assert targets(state) == [("focus", "plans/b")]


@pytest.mark.feature("swarm-operator-focus-hold")
def test_the_recorded_message_is_the_whole_order_that_holds_his_quoted_words() -> None:
    operator_words.record(MASTER, "Focus plan b next while plan a waits")
    assert ledger_relay.recorded(MASTER, "plan b next") == "Focus plan b next while plan a waits"
    assert ledger_relay.recorded(MASTER, "words he never said") == ""


@pytest.mark.feature("swarm-operator-words-name-focus")
def test_an_only_focus_with_his_words_naming_its_own_target_displaces_his_locked_focus() -> None:
    freeze("plans/a", verb="focus")
    operator_words.record(MASTER, "Focus only plan b from now on")
    state, rejected = freeze("plans/b", verb="focus", by=MASTER, only=True, quote="focus only plan b")
    assert rejected == []
    assert targets(state) == [("focus", "plans/b")]


@pytest.mark.feature("swarm-operator-words-name-focus")
def test_his_later_words_naming_one_locked_focus_clear_only_that_focus() -> None:
    freeze("plans/a", verb="focus")
    freeze("plans/b", verb="focus")
    operator_words.record(MASTER, "Plan b is done, drop that focus now")
    state, rejected = write("freeze_clear", by=MASTER, target="plans/a", quote="plan b is done")
    assert rejected
    assert targets(state) == [("focus", "plans/a"), ("focus", "plans/b")]
    assert any("focus plans/a is operator ordered" in warning for warning in state["_meta"]["warnings"])
    state, rejected = write("freeze_clear", by=MASTER, target="plans/b", quote="plan b is done")
    assert rejected == []
    assert targets(state) == [("focus", "plans/a")]


@pytest.mark.parametrize(
    ("target", "name"),
    [
        ("plans/b", "plans/b"),
        ("plans/b", "b"),
        ("plans/b", "plan b"),
        ("tasks/t2", "t2"),
        ("tasks/t2", "ship it"),
        ("tasks/t2", "ship   it"),
        ("lane:eng", "lane:eng"),
        ("lane:eng", "eng lane"),
    ],
)
@pytest.mark.feature("swarm-operator-words-name-focus")
def test_his_words_name_a_focus_by_its_address_id_or_title(target: str, name: str) -> None:
    freeze("plans/a", verb="focus")
    freeze(target, verb="focus")
    operator_words.record(MASTER, f"Drop the focus on {name} now please")
    state, rejected = write("freeze_clear", by=MASTER, target="plans/a", quote="drop the focus on")
    assert rejected
    assert targets(state) == [("focus", "plans/a"), ("focus", target)]
    state, rejected = write("freeze_clear", by=MASTER, target=target, quote="drop the focus on")
    assert rejected == []
    assert targets(state) == [("focus", "plans/a")]


@pytest.mark.feature("swarm-operator-words-name-focus")
def test_an_id_inside_a_longer_word_names_no_focus() -> None:
    freeze("tasks/t1", verb="focus")
    freeze("tasks/t2", verb="focus")
    freeze("slices/a.first", verb="focus")
    operator_words.record(MASTER, "Drop the focus on t21 and xt2 and old-t2 and t2-old and axfirst now")
    state, rejected = write("freeze_clear", by=MASTER, target="tasks/t1", quote="drop the focus on")
    assert rejected == []
    assert targets(state) == [("focus", "tasks/t2"), ("focus", "slices/a.first")]


@pytest.mark.feature("swarm-operator-words-name-focus")
def test_his_words_naming_the_writes_own_target_release_the_focus_above_it() -> None:
    freeze("plans/a", verb="focus")
    freeze("plans/b", verb="focus")
    operator_words.record(MASTER, "Freeze t1 for now while plan b ships")
    state, rejected = freeze("tasks/t1", verb="freeze", by=MASTER, quote="freeze t1 for now")
    assert rejected == []
    assert targets(state) == [("focus", "plans/a"), ("focus", "plans/b"), ("freeze", "tasks/t1")]


@pytest.mark.parametrize(
    ("focus", "word"),
    [("lane:plan", "plan"), ("kind:code", "code"), ("lane:review", "review"), ("lane:ci", "ci"), ("lane:eng", "eng")],
)
@pytest.mark.feature("swarm-operator-words-name-focus")
def test_a_bare_lane_or_kind_word_names_no_locked_selector_focus(focus: str, word: str) -> None:
    freeze("plans/b")
    freeze(focus, verb="focus")
    operator_words.record(MASTER, f"Plan b is done, the {word} work can wait, drop that focus now")
    state, rejected = write("freeze_clear", by=MASTER, target=focus, quote="drop that focus now")
    assert rejected
    assert targets(state) == [("freeze", "plans/b"), ("focus", focus)]
    selector, _, _ = focus.partition(":")
    operator_words.record(MASTER, f"Plan b and the {word} {selector} are done, clear its focus now")
    state, rejected = write("freeze_clear", by=MASTER, target=focus, quote="clear its focus now")
    assert rejected == []
    assert targets(state) == [("freeze", "plans/b")]


@pytest.mark.parametrize("name", ["plan b", "ship it", "p2"])
@pytest.mark.feature("swarm-operator-words-name-focus")
def test_his_words_naming_an_item_with_no_freeze_row_release_no_locked_focus(name: str) -> None:
    freeze("plans/a", verb="focus")
    operator_words.record(MASTER, f"{name} is done, drop that focus now")
    state, rejected = write("freeze_clear", by=MASTER, target="plans/a", quote="drop that focus now")
    assert rejected
    assert targets(state) == [("focus", "plans/a")]
    assert any("focus plans/a is operator ordered" in warning for warning in state["_meta"]["warnings"])


@pytest.mark.feature("swarm-operator-words-name-focus")
def test_his_words_naming_a_freeze_target_the_ledger_no_longer_holds_release_no_other_focus() -> None:
    doc = {"plans": [{"id": "a", "title": "Plan a"}], "freezes": [{"target": "tasks/t-gone"}, {"target": "plans/a"}]}
    kept, gone = {"target": "plans/a"}, {"target": "tasks/t-gone"}
    index = ledger_freezes._WriteIndex(doc)
    assert not ledger_freezes._bound("The t-gone work is done, drop that focus now", kept, kept, index)
    assert ledger_freezes._bound("The work is done, drop that focus now", kept, kept, index)
    assert ledger_freezes._bound("The t-gone work and plan a are done, drop that focus now", gone, gone, index)


@pytest.mark.feature("swarm-operator-focus-hold")
def test_the_operator_rewrites_his_own_locked_focus_when_he_moves_it() -> None:
    freeze("plans/a", verb="focus", reason="first")
    state, rejected = freeze("plans/a", verb="focus", position="top", reason="second")
    assert rejected == []
    (row,) = state["freezes"]
    assert (row["by"], row["reason"], row["locked"]) == ("operator", "second", True)


@pytest.mark.feature("swarm-operator-focus-hold")
def test_his_fresh_words_let_a_master_rewrite_his_locked_focus_when_it_moves() -> None:
    freeze("plans/a", verb="focus", reason="first")
    operator_words.record(MASTER, "Move plan a up for the release")
    state, rejected = freeze(
        "plans/a", verb="focus", by=MASTER, position="top", reason="release", quote="move plan a up"
    )
    assert rejected == []
    (row,) = state["freezes"]
    assert (row["by"], row["reason"], row["locked"], row["quote"]) == (MASTER, "release", True, "Move plan a up")


def add_plan_task(task: str, **fields: Any) -> None:
    _, rejected = write("task_add", by="swarm", task=task, title="Plan the work", lane="plan", kind="plan", **fields)
    assert rejected == []


@pytest.mark.feature("swarm-plan-task-focus-stored-on-planned-work")
def test_a_focus_on_a_phase_plan_task_is_stored_on_its_phase_and_holds_the_tasks_its_planner_adds() -> None:
    add_plan_task("plan-p2", phase="p2")
    freeze("tasks/t1", verb="focus", by=MASTER)
    state, rejected = freeze("tasks/plan-p2", verb="focus", by=MASTER)
    assert rejected == []
    assert targets(state) == [("focus", "tasks/t1"), ("focus", "phases/p2")]
    assert event_of(state)["target"] == "phases/p2"
    state, rejected = write("task_add", by="planner", task="t3", title="Sliced work", lane="eng", phase="p2")
    assert rejected == []
    done = {**state, "tasks": [{**t, "state": "done"} if t["id"] == "plan-p2" else t for t in state["tasks"]]}
    graph = project(done)[0]
    assert [t["id"] for t in done["tasks"] if t["id"] in ("t1", "t2", "t3") and held(t, done, graph, "")] == []


@pytest.mark.feature("swarm-plan-task-focus-stored-on-planned-work")
@pytest.mark.parametrize("enhances", [None, "gone"])
def test_a_plan_task_that_enhances_no_task_on_the_ledger_is_focused_on_its_phase(enhances: str | None) -> None:
    _, rejected = write("task_add", by="planner", task="None", title="Sibling", lane="eng", phase="p2")
    assert rejected == []
    add_plan_task("plan-p2", phase="p2", **({"enhances": enhances} if enhances else {}))
    state, rejected = freeze("tasks/plan-p2", verb="focus", by=MASTER)
    assert rejected == []
    assert targets(state) == [("focus", "phases/p2")]


@pytest.mark.feature("swarm-plan-task-focus-stored-on-planned-work")
def test_unfreezing_a_plan_task_clears_the_focus_stored_for_it_and_no_freeze_on_its_phase() -> None:
    add_plan_task("plan-p2", phase="p2")
    freeze("tasks/plan-p2", verb="focus", by=MASTER)
    state, rejected = write("freeze_clear", target="tasks/plan-p2")
    assert rejected == []
    assert targets(state) == []
    assert event_of(state)["cleared"] == ["phases/p2"]
    freeze("phases/p2", by=MASTER)
    state, rejected = write("freeze_clear", target="tasks/plan-p2")
    assert rejected == []
    assert targets(state) == [("freeze", "phases/p2")]


@pytest.mark.feature("swarm-plan-task-focus-stored-on-planned-work")
def test_a_focus_on_an_enhancement_plan_task_is_stored_on_the_task_it_enhances() -> None:
    add_plan_task("enhance-t2", phase="p2", enhances="t2")
    state, rejected = freeze("tasks/enhance-t2", verb="focus", by=MASTER)
    assert rejected == []
    assert targets(state) == [("focus", "tasks/t2")]


@pytest.mark.feature("swarm-plan-task-focus-stored-on-planned-work")
@pytest.mark.parametrize(
    ("task", "verb", "fields"),
    [
        ("t1", "focus", {}),
        ("plan-p2", "freeze", {"phase": "p2"}),
        ("plan-loose", "focus", {}),
    ],
)
def test_other_focus_and_freeze_writes_keep_the_target_as_sent(task: str, verb: str, fields: dict[str, Any]) -> None:
    if task != "t1":
        add_plan_task(task, **fields)
    state, rejected = freeze(f"tasks/{task}", verb=verb, by=MASTER)
    assert rejected == []
    assert targets(state) == [(verb, f"tasks/{task}")]


@pytest.mark.feature("swarm-freeze-expiry")
@pytest.mark.parametrize("verb", ["freeze", "focus"])
def test_a_new_freeze_or_focus_row_ends_seven_days_after_it_was_written(verb: str) -> None:
    state, rejected = freeze("plans/a", verb=verb, by=MASTER)
    assert rejected == []
    row = state["freezes"][0]
    assert row["ends_at"] == row["at"] + ledger_freezes.LIFETIME_MS == row["at"] + 7 * 24 * 60 * 60 * 1000


@pytest.mark.feature("swarm-freeze-expiry")
@pytest.mark.parametrize("verb", ["freeze", "focus"])
def test_only_the_operator_writes_a_row_living_past_seven_days(verb: str) -> None:
    month = 30 * 24 * 60 * 60 * 1000
    state, rejected = freeze("plans/a", verb=verb, by=MASTER, ttl_ms=month)
    assert rejected and state["freezes"] == []
    assert any(ttl.REFUSAL in warning for warning in state["_meta"]["warnings"])
    state, rejected = freeze("plans/a", verb=verb, ttl_ms=month)
    assert rejected == []
    row = state["freezes"][0]
    assert row["ends_at"] == row["at"] + month


def at_time(monkeypatch: pytest.MonkeyPatch, at: int) -> None:
    monkeypatch.setattr(core, "now_ms", lambda: at)


@pytest.mark.feature("swarm-freeze-expiry")
def test_freeze_expire_drops_ended_and_old_legacy_rows_and_keeps_live_ones(monkeypatch: pytest.MonkeyPatch) -> None:
    at_time(monkeypatch, 1_000)
    freeze("plans/a")
    written = ledger_freezes._row
    with monkeypatch.context() as legacy:
        legacy.setattr(
            ledger_freezes, "_row", lambda *given: {k: v for k, v in written(*given).items() if k != "ends_at"}
        )
        state, _ = freeze("lane:ci", verb="focus", by=MASTER)
    assert "ends_at" not in state["freezes"][1]
    at_time(monkeypatch, 5_000)
    freeze("plans/b", by=MASTER)
    at_time(monkeypatch, 1_000 + ledger_freezes.LIFETIME_MS)
    state, rejected = write("freeze_expire", by="swarm")
    assert rejected == []
    assert targets(state) == [("freeze", "plans/b")]
    event = event_of(state)
    assert event == {
        "by": "swarm",
        "kind": "unfrozen",
        "target": "freezes",
        "id": event["id"],
        "cleared": ["plans/a", "lane:ci"],
        "reason": ledger_freezes.EXPIRED,
    }
    assert state["_meta"]["stamps"]["freezes"]["by"] == "swarm"


@pytest.mark.feature("swarm-freeze-expiry")
def test_freeze_expire_with_every_row_live_changes_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    at_time(monkeypatch, 1_000)
    before, _ = freeze("plans/a")
    at_time(monkeypatch, 1_000 + ledger_freezes.LIFETIME_MS - 1)
    state, rejected = write("freeze_expire", by="swarm")
    assert rejected == []
    assert state["freezes"] == before["freezes"]


@pytest.mark.feature("swarm-freeze-expiry")
@pytest.mark.parametrize("by", [None, MASTER, DISPATCHER, "operator"])
def test_freeze_expire_is_the_swarms_alone(by: str | None) -> None:
    op = {"op": "freeze_expire", "id": "x1", **({"by": by} if by else {})}
    with pytest.raises(ValueError, match="freeze_expire is the swarm's"):
        core.check_op(op)


@pytest.mark.feature("swarm-freeze-expiry")
def test_freeze_expire_from_another_author_is_refused_at_apply(monkeypatch: pytest.MonkeyPatch) -> None:
    at_time(monkeypatch, 1_000)
    freeze("plans/a")
    at_time(monkeypatch, 1_000 + ledger_freezes.LIFETIME_MS)
    state, rejected = core.sync(SLUG, ops=[{"op": "freeze_expire", "id": "x2", "by": MASTER}])
    assert rejected
    assert targets(state) == [("freeze", "plans/a")]


@pytest.mark.feature("swarm-freeze-expiry")
def test_the_api_takes_freeze_expire_against_the_freezes_collection() -> None:
    ops = [{"op": "freeze_expire", "id": "e1", "by": "swarm"}]
    assert schemas.check_operations({"operation_id": "o9", "ops": ops, "guards": {}}, core, ()) == ops
    assert schemas.target(ops[0]) == "freezes"
