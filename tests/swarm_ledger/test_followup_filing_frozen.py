import argparse
from dataclasses import fields
from types import SimpleNamespace
from typing import Any

import pytest

from hooks.context import documentation_session, operator_words
from scripts.swarm import ledger_events
from scripts.swarm_ledger import (
    ledger,
    ledger_agent_ops,
    ledger_freezes,
    ledger_rank,
    ledger_tasks,
    models,
    plan_ranges,
)
from scripts.swarm_ledger.api import schemas
from scripts.swarm_ledger.api.errors import APIError

MASTER = "master@abcdef-0001"
WORDS = "make this follow up urgent"
REFUSED = "task f1 is a follow up: urgent rank or focus requires the operator's verified words"
RANK_REFUSED = f"{REFUSED}; relay them with task set f1 rank=urgent --quote"
UNFREEZE_REFUSED = f"{REFUSED}; relay them with unfreeze tasks/f1 --quote"
FROZEN = {
    "id": "add-freeze",
    "verb": "freeze",
    "target": "tasks/f1",
    "by": "swarm",
    "at": 123456,
    "reason": "follow up not critical",
    "ends_at": 123456 + ledger_freezes.LIFETIME_MS,
}
ADD = {"op": "task_add", "id": "add", "by": MASTER, "task": "f1", "title": "Follow up", "lane": "eng", "phase": "p1"}


def context() -> Any:
    events: list[dict[str, Any]] = []
    stamps: dict[str, Any] = {}

    def record(by: str, kind: str, target: str, **extra: Any) -> None:
        events.append({"by": by, "kind": kind, "target": target, **extra})

    return SimpleNamespace(
        at=123456,
        refused=[],
        record=record,
        stamp=lambda path, by: stamps.update({path: {"by": by}}),
        meta={"members": {MASTER: {"role": "orchestrator"}}},
        slug="proof",
        events=events,
        stamps=stamps,
        dirty=False,
        dropped=[],
        author=lambda name: name,
    )


@pytest.fixture
def doc(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    monkeypatch.setattr(plan_ranges, "anchors", lambda *_: [])
    return {"phases": [{"id": "p1", "title": "Phase", "description": "Work"}], "tasks": [], "freezes": []}


@pytest.mark.feature("swarm-followup-filing-frozen")
@pytest.mark.parametrize("mark", [{}, {"follow_up": False}])
def test_ordinary_filing_keeps_its_behavior(doc: dict[str, Any], mark: dict[str, Any]) -> None:
    done = context()
    assert ledger_tasks._add(doc, {**ADD, **mark}, done)
    assert doc["tasks"][0]["state"] == "open"
    assert doc["freezes"] == []
    assert not done.refused


@pytest.mark.feature("swarm-followup-filing-frozen")
def test_followup_still_bypasses_slice_requirements(doc: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(plan_ranges, "anchors", lambda *_: ["first"])
    assert ledger_tasks._add(doc, {**ADD, "follow_up": True}, context())
    assert not {"slice", "plan_slice", "plan_lines"} & doc["tasks"][0].keys()


@pytest.mark.feature("swarm-followup-filing-frozen")
def test_ordinary_urgency_and_focus_remain_allowed(doc: dict[str, Any]) -> None:
    done = context()
    assert ledger_tasks._add(doc, {**ADD, "rank": "urgent"}, done)
    assert ledger_freezes.apply(
        doc, {"op": "freeze_set", "id": "focus", "by": MASTER, "verb": "focus", "target": "tasks/f1"}, done
    )
    assert doc["freezes"][0]["verb"] == "focus"


@pytest.mark.feature("swarm-followup-filing-frozen")
def test_followup_filing_writes_a_swarm_freeze(doc: dict[str, Any]) -> None:
    done = context()
    assert ledger_tasks._add(doc, {**ADD, "follow_up": True}, done)
    assert doc["tasks"][0]["state"] == "open"
    assert doc["freezes"] == [FROZEN]
    assert done.stamps["freezes"] == {"by": "swarm"}
    frozen = {key: FROZEN[key] for key in ("id", "reason")}
    assert {"by": "swarm", "kind": "frozen", "target": "tasks/f1", **frozen} in done.events


@pytest.mark.feature("swarm-followup-filing-frozen")
def test_a_task_filed_with_no_plan_slice_files_open(doc: dict[str, Any]) -> None:
    done = context()
    assert ledger_tasks._add(doc, {**ADD, "plan_slice": "none"}, done)
    assert doc["tasks"][0]["follow_up"] is True
    assert doc["freezes"] == []
    assert done.refused == []


@pytest.mark.feature("swarm-followup-filing-frozen")
def test_critical_filing_stays_open_without_focus(doc: dict[str, Any]) -> None:
    assert ledger_tasks._add(doc, {**ADD, "follow_up": True, "critical": True}, context())
    assert doc["tasks"][0]["critical"] is True
    assert doc["tasks"][0]["state"] == "open"
    assert doc["tasks"][0].get("rank", "normal") == "normal"
    assert doc["freezes"] == []


@pytest.mark.feature("swarm-followup-filing-frozen")
@pytest.mark.parametrize("recorded", [True, False])
def test_filing_quote_exemption_requires_verified_words(doc: dict[str, Any], recorded: bool) -> None:
    if recorded:
        operator_words.record(MASTER, WORDS)
    assert ledger_tasks._add(doc, {**ADD, "follow_up": True, "quote": WORDS}, context())
    assert bool(doc["freezes"]) is not recorded


@pytest.mark.feature("swarm-followup-filing-frozen")
def test_an_ordered_phase_still_freezes_its_new_followups(doc: dict[str, Any]) -> None:
    doc["phases"][0]["ordered"] = {"at": 42, "by": "operator", "quote": WORDS}
    assert ledger_tasks._add(doc, {**ADD, "follow_up": True}, context())
    assert doc["freezes"] == [FROZEN]


@pytest.mark.feature("swarm-followup-filing-frozen")
@pytest.mark.parametrize("critical", [False, True])
@pytest.mark.parametrize("route", ["task_add", "task_rank", "task_update"])
def test_followup_urgency_requires_operator_words(doc: dict[str, Any], critical: bool, route: str) -> None:
    done = context()
    followup = {**ADD, "follow_up": True, "critical": critical}
    if route == "task_add":
        accepted = ledger_tasks._add(doc, {**followup, "rank": "urgent"}, done)
    else:
        assert ledger_tasks._add(doc, followup, done)
        doc["freezes"] = []
        op = {"op": route, "id": "rank", "by": MASTER, "item": "tasks/f1"}
        if route == "task_rank":
            accepted = ledger_rank.apply(doc, {**op, "rank": "urgent"}, done)
        else:
            accepted = ledger_tasks.apply(doc, {**op, "fields": {"rank": "urgent"}}, done)
    assert accepted is False
    assert done.refused[-1] == (REFUSED if route == "task_add" else RANK_REFUSED)
    assert not any(task.get("rank") == "urgent" for task in doc["tasks"])


@pytest.mark.feature("swarm-followup-filing-frozen")
@pytest.mark.parametrize("recorded", [True, False])
@pytest.mark.parametrize("target", ["tasks/f1", "phases/p1", "lane:eng", "kind:code"])
@pytest.mark.parametrize("critical", [False, True])
def test_followup_focus_checks_words_before_removing_the_freeze(
    doc: dict[str, Any], recorded: bool, target: str, critical: bool
) -> None:
    done = context()
    assert ledger_tasks._add(doc, {**ADD, "follow_up": True, "critical": critical}, done)
    before = list(doc["freezes"])
    if recorded:
        operator_words.record(MASTER, WORDS)
    op = {"op": "freeze_set", "id": "focus", "by": MASTER, "verb": "focus", "target": target, "quote": WORDS}
    held = target != "tasks/f1" and not critical
    assert ledger_freezes.apply(doc, op, done) is (recorded or held)
    if recorded or held:
        focus = next(row for row in doc["freezes"] if row["verb"] == "focus")
        assert focus["target"] == target
        assert focus.get("quote") == (WORDS if recorded else None)
    else:
        assert doc["freezes"] == before
        assert done.refused == [REFUSED]
    lifted = recorded and target in ("tasks/f1", "phases/p1")
    assert (FROZEN in doc["freezes"]) is (not critical and not lifted)


@pytest.mark.feature("swarm-followup-filing-frozen")
def test_an_unquoted_phase_focus_keeps_its_followups_frozen_and_lifts_planned_work(doc: dict[str, Any]) -> None:
    done = context()
    assert ledger_tasks._add(doc, {**ADD, "follow_up": True}, done)
    assert ledger_tasks._add(doc, {**ADD, "task": "t1", "title": "Planned"}, done)
    planned = {"id": "planned", "verb": "freeze", "target": "tasks/t1", "by": MASTER, "at": 1, "reason": ""}
    doc["freezes"].append(planned)
    op = {"op": "freeze_set", "id": "focus", "by": MASTER, "verb": "focus", "target": "phases/p1"}
    assert ledger_freezes.apply(doc, op, done)
    assert done.refused == []
    assert FROZEN in doc["freezes"]
    assert planned not in doc["freezes"]
    assert [row["target"] for row in doc["freezes"] if row["verb"] == "focus"] == ["phases/p1"]


@pytest.mark.feature("swarm-followup-filing-frozen")
@pytest.mark.parametrize(("verb", "target", "only"), [("freeze", "tasks/f1", False), ("focus", "phases/p2", True)])
def test_an_unquoted_write_still_drops_a_focus_on_a_followup_it_displaces(
    doc: dict[str, Any], verb: str, target: str, only: bool
) -> None:
    doc["phases"].append({"id": "p2", "title": "Next", "description": "Work"})
    done = context()
    assert ledger_tasks._add(doc, {**ADD, "follow_up": True, "critical": True}, done)
    focus = {"id": "kept", "verb": "focus", "target": "tasks/f1", "by": MASTER, "at": 1, "reason": ""}
    doc["freezes"].append(focus)
    op = {"op": "freeze_set", "id": "write", "by": MASTER, "verb": verb, "target": target, "only": only}
    assert ledger_freezes.apply(doc, op, done)
    assert [(row["verb"], row["target"]) for row in doc["freezes"]] == [(verb, target)]


@pytest.mark.feature("swarm-followup-filing-frozen")
@pytest.mark.parametrize("recorded", [True, False])
def test_a_phase_focus_that_lifts_a_slice_freeze_over_a_followup_needs_operator_words(
    doc: dict[str, Any], recorded: bool
) -> None:
    doc["slices"] = [{"id": "s1", "phase": "phases/p1"}]
    done = context()
    assert ledger_tasks._add(doc, {**ADD, "follow_up": True, "critical": True}, done)
    doc["tasks"][0]["slice"] = "slices/s1"
    held = {"id": "slice", "verb": "freeze", "target": "slices/s1", "by": MASTER, "at": 1, "reason": ""}
    doc["freezes"].append(held)
    if recorded:
        operator_words.record(MASTER, WORDS)
    op = {"op": "freeze_set", "id": "focus", "by": MASTER, "verb": "focus", "target": "phases/p1", "quote": WORDS}
    assert ledger_freezes.apply(doc, op, done) is recorded
    assert (held in doc["freezes"]) is not recorded
    assert done.refused == ([] if recorded else [REFUSED])


@pytest.mark.feature("swarm-followup-filing-frozen")
@pytest.mark.parametrize("recorded", [True, False])
@pytest.mark.parametrize("target", ["lane:eng", "kind:code", "phases/p1"])
def test_unfreezing_a_followup_under_a_focus_needs_operator_words(
    doc: dict[str, Any], recorded: bool, target: str
) -> None:
    done = context()
    assert ledger_tasks._add(doc, {**ADD, "follow_up": True}, done)
    doc["freezes"].append({"id": "focus", "verb": "focus", "target": target, "by": MASTER, "at": 1, "reason": ""})
    if recorded:
        operator_words.record(MASTER, WORDS)
    clear = {"op": "freeze_clear", "id": "clear", "by": MASTER, "target": "tasks/f1", "quote": WORDS}
    assert ledger_freezes.apply(doc, clear, done) is recorded
    assert (FROZEN in doc["freezes"]) is not recorded
    assert done.refused == ([] if recorded else [UNFREEZE_REFUSED])


@pytest.mark.feature("swarm-followup-filing-frozen")
@pytest.mark.parametrize("follow_up", [True, False])
def test_unfreezing_a_task_no_focus_covers_needs_no_words(doc: dict[str, Any], follow_up: bool) -> None:
    done = context()
    assert ledger_tasks._add(doc, {**ADD, "follow_up": follow_up}, done)
    doc["freezes"] = [FROZEN, {"id": "other", "verb": "focus", "target": "lane:ci", "by": MASTER, "at": 1}]
    clear = {"op": "freeze_clear", "id": "clear", "by": MASTER, "target": "tasks/f1"}
    assert ledger_freezes.apply(doc, clear, done)
    assert FROZEN not in doc["freezes"]
    assert done.refused == []


@pytest.mark.feature("swarm-followup-filing-frozen")
@pytest.mark.parametrize(("kind", "focus"), [("ops", "kind:ops"), (None, "kind:code")])
def test_unfreezing_a_followup_under_its_own_kind_focus_needs_operator_words(
    doc: dict[str, Any], kind: str | None, focus: str
) -> None:
    done = context()
    assert ledger_tasks._add(doc, {**ADD, "follow_up": True}, done)
    if kind is None:
        doc["tasks"][0].pop("kind", None)
    else:
        doc["tasks"][0]["kind"] = kind
    doc["freezes"].append({"id": "focus", "verb": "focus", "target": focus, "by": MASTER, "at": 1, "reason": ""})
    clear = {"op": "freeze_clear", "id": "clear", "by": MASTER, "target": "tasks/f1"}
    assert ledger_freezes.apply(doc, clear, done) is False
    assert FROZEN in doc["freezes"]
    assert done.refused == [UNFREEZE_REFUSED]


@pytest.mark.feature("swarm-followup-filing-frozen")
def test_the_operators_own_hand_lifts_a_followup_freeze_under_a_focus(doc: dict[str, Any]) -> None:
    done = context()
    assert ledger_tasks._add(doc, {**ADD, "follow_up": True}, done)
    doc["freezes"].append({"id": "focus", "verb": "focus", "target": "lane:eng", "by": MASTER, "at": 1, "reason": ""})
    assert ledger_freezes.apply(doc, {"op": "freeze_clear", "id": "clear", "target": "tasks/f1"}, done)
    assert FROZEN not in doc["freezes"]
    assert done.refused == []


@pytest.mark.feature("swarm-followup-filing-frozen")
def test_a_freeze_on_a_removed_task_clears_in_a_ledger_without_tasks(doc: dict[str, Any]) -> None:
    done = context()
    del doc["tasks"]
    doc["freezes"] = [FROZEN]
    clear = {"op": "freeze_clear", "id": "clear", "by": MASTER, "target": "tasks/f1"}
    assert ledger_freezes.apply(doc, clear, done)
    assert doc["freezes"] == []
    assert done.refused == []


@pytest.mark.feature("swarm-followup-filing-frozen")
def test_verified_urgent_update_on_an_open_followup_is_allowed(doc: dict[str, Any]) -> None:
    done = context()
    assert ledger_tasks._add(doc, {**ADD, "follow_up": True, "critical": True}, done)
    operator_words.record(MASTER, WORDS)
    op = {
        "op": "task_update",
        "id": "rank",
        "by": MASTER,
        "item": "tasks/f1",
        "fields": {"rank": "urgent"},
        "quote": WORDS,
    }
    assert ledger_tasks.apply(doc, op, done)
    assert doc["tasks"][0]["rank"] == "urgent"
    assert done.stamps["tasks/f1/rank"]["by"] == "operator"


@pytest.mark.feature("swarm-followup-filing-frozen")
@pytest.mark.parametrize("critical", [False, True])
def test_the_operator_may_set_a_followup_urgent_through_task_update(doc: dict[str, Any], critical: bool) -> None:
    done = context()
    assert ledger_tasks._add(doc, {**ADD, "follow_up": True, "critical": critical}, done)
    doc["freezes"] = []
    op = {"op": "task_update", "id": "rank", "by": "operator", "item": "tasks/f1", "fields": {"rank": "urgent"}}
    assert ledger_tasks.apply(doc, op, done)
    assert not done.refused
    assert doc["tasks"][0]["rank"] == "urgent"


@pytest.mark.feature("swarm-followup-filing-frozen")
@pytest.mark.parametrize("command", [["followup", "add", "Fix the issue"], ["task", "add", "f1", "Fix", "--follow-up"]])
def test_critical_cli_payload_passes_schema(command: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[dict[str, Any]] = []
    monkeypatch.setattr(
        ledger, "send", lambda args, kind, **values: sent.append({"op": kind, "id": "new", "by": MASTER, **values})
    )
    args = ledger.build_parser().parse_args(["--slug", "proof", "--as", MASTER, *command, "--critical"])
    (ledger.cmd_followup if command[0] == "followup" else ledger.cmd_task)(args)
    assert sent[0]["critical"] is True
    schemas.validate(schemas.operation_schema(sent[0]["op"]), sent[0])


@pytest.mark.feature("swarm-followup-filing-frozen")
@pytest.mark.parametrize("kind", ["add_item", "task_add"])
def test_critical_schema_rejects_nonbooleans(kind: str) -> None:
    op = (
        {"op": kind, "id": "new", "by": MASTER, "list": "followups", "text": "Fix the issue"}
        if kind == "add_item"
        else ADD
    )
    for value in (True, False):
        schemas.validate(schemas.operation_schema(kind), {**op, "critical": value})
    with pytest.raises(APIError):
        schemas.validate(schemas.operation_schema(kind), {**op, "critical": "yes"})


@pytest.mark.feature("swarm-followup-filing-frozen")
def test_critical_followup_is_stored_and_carried_in_its_notice(doc: dict[str, Any]) -> None:
    done = context()
    op = {"op": "add_item", "id": "fu", "by": MASTER, "list": "followups", "text": "Fix the issue", "critical": True}
    assert ledger_agent_ops.apply(doc, op, done)
    assert doc["followups"][0]["critical"] is True
    event = done.events[-1]
    assert event["critical"] is True
    notice = ledger_events._describe("proof", event, {})
    assert notice.splitlines()[0] == f"{MASTER} added a critical follow-up fu on ledger proof: Fix the issue"


@pytest.mark.feature("swarm-followup-filing-frozen")
def test_followup_model_keeps_critical_as_metadata() -> None:
    critical = next(field for field in fields(models.FollowUp) if field.name == "critical")
    assert critical.default is False
    assert not critical.metadata


@pytest.mark.feature("swarm-followup-filing-frozen")
def test_quoted_task_filing_carries_its_words_to_the_add(monkeypatch: pytest.MonkeyPatch) -> None:
    posted: list[dict[str, Any]] = []
    monkeypatch.setattr(ledger, "his_words", lambda *_: None)
    monkeypatch.setattr(ledger, "order_refusal", lambda *_: "")
    monkeypatch.setattr(ledger, "post", lambda args, ops: posted.extend(ops) or {})
    args = argparse.Namespace(quote=WORDS, name=MASTER)
    ledger.filing(args, "task_add", "tasks/f1", {**ADD, "follow_up": True})
    assert posted[0]["quote"] == WORDS


@pytest.mark.feature("swarm-followup-filing-frozen")
def test_the_operator_may_promote_a_critical_followup_directly(doc: dict[str, Any]) -> None:
    done = context()
    assert ledger_tasks._add(doc, {**ADD, "follow_up": True, "critical": True}, done)
    assert ledger_rank.apply(doc, {"op": "task_rank", "id": "rank", "item": "tasks/f1", "rank": "urgent"}, done)
    assert ledger_freezes.apply(doc, {"op": "freeze_set", "id": "focus", "target": "tasks/f1", "verb": "focus"}, done)
    assert doc["tasks"][0]["rank"] == "urgent"
    assert doc["freezes"][0]["by"] == "operator"
    assert not done.refused


@pytest.mark.feature("swarm-followup-filing-frozen")
@pytest.mark.parametrize("closed_fields", [{"done": True}, {"state": "done"}, {"out_of_scope": True}])
def test_completed_followups_do_not_block_an_ordinary_phase_focus(
    doc: dict[str, Any], closed_fields: dict[str, Any]
) -> None:
    done = context()
    assert ledger_tasks._add(doc, {**ADD, "follow_up": True, "critical": True}, done)
    doc["tasks"][0].update(closed_fields)
    assert ledger_freezes.apply(
        doc, {"op": "freeze_set", "id": "focus", "by": MASTER, "target": "phases/p1", "verb": "focus"}, done
    )
    assert not done.refused


@pytest.mark.feature("swarm-followup-filing-frozen")
@pytest.mark.parametrize("critical", ["yes", 1, None])
def test_direct_filing_rejects_nonboolean_critical(critical: Any) -> None:
    with pytest.raises(ValueError, match="critical"):
        ledger_tasks.check({**ADD, "follow_up": True, "critical": critical})
    with pytest.raises(ValueError, match="critical"):
        ledger_agent_ops.check(
            {"op": "add_item", "id": "fu", "by": MASTER, "list": "followups", "text": "Fix", "critical": critical}
        )


@pytest.mark.feature("swarm-followup-filing-frozen")
@pytest.mark.parametrize("quote", [True, None, ""])
def test_task_filing_quotes_must_be_nonempty_text(quote: Any) -> None:
    with pytest.raises(ValueError, match=r"^task_add quote must be the operator words as nonempty text$"):
        ledger_tasks.check({**ADD, "follow_up": True, "quote": quote})


@pytest.mark.feature("swarm-followup-filing-frozen")
def test_followup_filing_starts_the_freezes_list(doc: dict[str, Any]) -> None:
    del doc["freezes"]
    assert ledger_tasks._add(doc, {**ADD, "follow_up": True}, context())
    assert doc["freezes"] == [FROZEN]


@pytest.mark.feature("swarm-followup-filing-frozen")
def test_generated_documentation_followups_file_open(doc: dict[str, Any]) -> None:
    filed = {**ADD, **documentation_session.TASK_DEFAULTS, "by": "swarm"}
    assert ledger_tasks._add(doc, filed, context())
    assert doc["tasks"][0]["follow_up"] is True
    assert doc["freezes"] == []


@pytest.mark.feature("swarm-followup-filing-frozen")
@pytest.mark.parametrize(("words", "admitted"), [(WORDS, True), ("the master should file it", False)])
def test_urgent_filing_needs_verified_words_that_name_urgent(doc: dict[str, Any], words: str, admitted: bool) -> None:
    operator_words.record(MASTER, words)
    done = context()
    filed = {**ADD, "follow_up": True, "rank": "urgent", "quote": words}
    assert ledger_tasks._add(doc, filed, done) is admitted
    if admitted:
        assert doc["tasks"][0]["rank"] == "urgent"
        assert doc["freezes"] == []
    else:
        assert done.refused == [REFUSED]
        assert doc["tasks"] == []


@pytest.mark.feature("swarm-followup-filing-frozen")
@pytest.mark.parametrize(("stored", "change"), [(True, False), (False, True)])
def test_urgent_update_judges_the_follow_up_flag_before_and_after(
    doc: dict[str, Any], stored: bool, change: bool
) -> None:
    done = context()
    assert ledger_tasks._add(doc, {**ADD, "follow_up": stored, "critical": stored}, done)
    fields = {"follow_up": change, "rank": "urgent"}
    op = {"op": "task_update", "id": "rank", "by": MASTER, "item": "tasks/f1", "fields": fields}
    assert ledger_tasks.apply(doc, op, done) is False
    assert done.refused[-1] == RANK_REFUSED
    assert doc["tasks"][0].get("rank", "normal") == "normal"


@pytest.mark.feature("swarm-followup-filing-frozen")
def test_a_phase_move_keeps_an_operator_ranked_followup_movable(doc: dict[str, Any]) -> None:
    doc["phases"].append({"id": "p2", "title": "Next", "description": "Work"})
    done = context()
    assert ledger_tasks._add(doc, {**ADD, "follow_up": True, "critical": True}, done)
    doc["tasks"][0]["rank"] = "urgent"
    op = {"op": "task_update", "id": "move", "by": MASTER, "item": "tasks/f1", "fields": {"phase": "p2"}}
    assert ledger_tasks.apply(doc, op, done)
    assert not done.refused
    assert doc["tasks"][0]["phase"] == "p2"


@pytest.mark.feature("swarm-followup-filing-frozen")
def test_focus_walks_past_closed_and_frozen_followups_to_an_open_one(doc: dict[str, Any]) -> None:
    done = context()
    assert ledger_tasks._add(doc, {**ADD, "task": "f0", "follow_up": True, "critical": True}, done)
    doc["tasks"][0]["done"] = True
    assert ledger_tasks._add(doc, {**ADD, "follow_up": True}, done)
    assert ledger_tasks._add(doc, {**ADD, "task": "f2", "follow_up": True, "critical": True}, done)
    op = {"op": "freeze_set", "id": "focus", "by": MASTER, "verb": "focus", "target": "lane:eng"}
    assert ledger_freezes.apply(doc, op, done) is False
    assert done.refused == [REFUSED.replace("f1", "f2")]


@pytest.mark.feature("swarm-followup-filing-frozen")
def test_a_kind_focus_covers_a_followup_filed_without_a_kind(doc: dict[str, Any]) -> None:
    done = context()
    assert ledger_tasks._add(doc, {**ADD, "follow_up": True, "critical": True}, done)
    del doc["tasks"][0]["kind"]
    op = {"op": "freeze_set", "id": "focus", "by": MASTER, "verb": "focus", "target": "kind:code"}
    assert ledger_freezes.apply(doc, op, done) is False
    assert done.refused == [REFUSED]


@pytest.mark.feature("swarm-followup-filing-frozen")
def test_a_kind_focus_passes_a_followup_of_another_kind(doc: dict[str, Any]) -> None:
    done = context()
    assert ledger_tasks._add(doc, {**ADD, "follow_up": True, "critical": True}, done)
    doc["tasks"][0]["kind"] = "ops"
    op = {"op": "freeze_set", "id": "focus", "by": MASTER, "verb": "focus", "target": "kind:code"}
    assert ledger_freezes.apply(doc, op, done)
    assert not done.refused


@pytest.mark.feature("swarm-followup-filing-frozen")
def test_a_lane_focus_on_a_ledger_without_tasks_or_freezes_is_written() -> None:
    doc: dict[str, Any] = {"phases": [{"id": "p1", "title": "Phase", "description": "Work"}]}
    op = {"op": "freeze_set", "id": "focus", "by": MASTER, "verb": "focus", "target": "lane:eng"}
    assert ledger_freezes.apply(doc, op, context())
    assert [row["target"] for row in doc["freezes"]] == ["lane:eng"]


@pytest.mark.feature("swarm-followup-filing-frozen")
@pytest.mark.parametrize("mark", [{}, {"follow_up": False}])
def test_critical_is_refused_on_a_task_that_is_no_follow_up(mark: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match=r"^task_add critical applies only to a follow up task$"):
        ledger_tasks.check({**ADD, **mark, "critical": True})
    ledger_tasks.check({**ADD, **mark, "critical": False})
    ledger_tasks.check({**ADD, "follow_up": True, "critical": True})


@pytest.mark.feature("swarm-followup-filing-frozen")
@pytest.mark.parametrize("flag", ["needs_operator", "critical"])
@pytest.mark.parametrize(("listed", "value"), [("questions", True), ("followups", "yes")])
def test_followup_flags_are_booleans_on_followups_only(flag: str, listed: str, value: Any) -> None:
    op = {"op": "add_item", "id": "fu", "by": MASTER, "list": listed, "text": "Fix the issue", flag: value}
    with pytest.raises(ValueError, match=rf"^{flag} is a boolean flag on a follow-up$"):
        ledger_agent_ops.check(op)


@pytest.mark.feature("swarm-followup-filing-frozen")
@pytest.mark.parametrize(
    ("command", "text"),
    [("followup", "mark the follow up critical"), ("task", "file a critical follow up task without a freeze")],
)
def test_critical_flags_say_what_they_file(
    command: str, text: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("COLUMNS", "200")
    with pytest.raises(SystemExit):
        ledger.build_parser().parse_args([command, "--help"])
    assert any(line.split() == ["--critical", *text.split()] for line in capsys.readouterr().out.splitlines())
