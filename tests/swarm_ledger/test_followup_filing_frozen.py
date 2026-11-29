import argparse
from dataclasses import fields
from types import SimpleNamespace
from typing import Any

import pytest

from hooks.context import operator_words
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
    freeze = doc["freezes"][0]
    assert {key: freeze[key] for key in ("verb", "target", "by", "at", "reason")} == {
        "verb": "freeze",
        "target": "tasks/f1",
        "by": "swarm",
        "at": done.at,
        "reason": "follow up not critical",
    }
    assert freeze["id"]
    assert done.stamps["freezes"]["by"] == "swarm"
    assert any(event["kind"] == "frozen" and event["target"] == "tasks/f1" for event in done.events)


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
def test_operator_ordered_phase_exempts_filing_freeze(doc: dict[str, Any]) -> None:
    doc["phases"][0]["ordered"] = {"at": 42, "by": "operator", "quote": WORDS}
    assert ledger_tasks._add(doc, {**ADD, "follow_up": True}, context())
    assert doc["freezes"] == []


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
    assert "operator" in done.refused[-1] and "follow up" in done.refused[-1]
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
    assert ledger_freezes.apply(doc, op, done) is recorded
    if recorded:
        focus = next(row for row in doc["freezes"] if row["verb"] == "focus")
        assert focus["target"] == target
        assert focus["quote"] == WORDS
    else:
        assert doc["freezes"] == before
        assert done.refused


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
    assert "critical" in notice.lower()
    assert "Fix the issue" in notice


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
