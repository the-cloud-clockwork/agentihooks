"""The plan trace reads its own task and the few rows it needs, and judges as it does on the whole ledger."""

import argparse
import json
import os
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

from scripts.gates import intent
from scripts.swarm import cli, trace_plan
from scripts.swarm.ledger_client import LedgerClient, LedgerUnreachable
from scripts.swarm_ledger import ledger_artifacts, ledger_workspace, storage
from scripts.swarm_ledger.repository.folder import ledger_folder
from tests.swarm.test_trace_plan import Recorder, answers

SLUG, ME = "trace-rows", "engineer@a1b2c3-0001"
PLAN = f"http://127.0.0.1:8765/artifacts/{SLUG}/plan1.md"
TEXT = """## Build
<!-- slice: frame -->
### Frame
- shared: the walls
- twin: the roof
<!-- slice: loner -->
### Loner
- a kennel for the loner
"""
RULING = {"id": "c1", "by": "master@a1b2c3-0002", "at": 5, "text": "In scope: a dog door\nCovered: the door is built"}
KEPT = [{"what": "walls", "areas": ["doghouse"], "why": "it shelters the dog", "kept": True}]
SLICED = {"plan_lines": "2-5", "plan_slice": "frame"}
TASKS: dict[str, dict[str, Any]] = {
    "plain": {"phase": "p1", "comments": [RULING], "territory": ["doghouse"]},
    "shared": {"phase": "p1", **SLICED},
    "twin": {"phase": "p1", **SLICED},
    "named": {"phase": "p1", "plan_lines": "6-8", "plan_slice": "loner"},
    "loner": {"phase": "p2"},
    "loose": {"plan_url": PLAN, **SLICED},
    "looser": {"plan_url": PLAN, **SLICED},
    "halved": {"phase": "p1", "plan_lines": "1-8", "split": ["1-5", "6-8"]},
}
LOST = f"ledger {SLUG}: the ledger writer took export on {SLUG} and sent no answer"


@pytest.fixture
def whole(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """The whole document of a stored ledger holding ``TASKS`` and the plan their lines count in."""
    stored: Any = storage.default()
    stored.create(SLUG, {"title": "Doghouse", "phases": [{"title": "Build", "description": "Build it."}]}, size="swarm")
    document: dict[str, Any] = stored.export_document(SLUG) | {"overview": "Keep the dog warm."}
    phase = {"depends_on": [], "done": False, "comments": []}
    document["phases"] = [
        {"id": "p1", "title": "Build", "description": "Build it.", "plan_ref": {"artifact": PLAN, "lines": "1-8"}},
        {"id": "p2", "title": "Paint", "description": "Paint it."},
    ]
    document["phases"] = [{**phase, **each} for each in document["phases"]]
    document["tasks"] = [
        {"id": key, "title": f"The {key}", "description": f"Do {key}.", "state": "open", "lane": "eng", **fields}
        for key, fields in TASKS.items()
    ]
    document["plans"] = [{"id": "plan1", "title": "Doghouse", "artifact": PLAN, "url": PLAN}]
    document["artifacts"] = [{"id": "a1", "title": "Doghouse", "plan": True, "file": {"id": "plan1.md"}}]
    document["followups"] = [{"id": "f1", "by": "swarm", "text": "Cut from the plan: a dog bed", "done": False}]
    stored.import_document(SLUG, document, replace=True)

    def text(slug: str, file_id: str) -> bytes:
        return {(SLUG, "plan1.md"): TEXT.encode()}[(slug, file_id)]

    monkeypatch.setattr(ledger_artifacts, "read", text)
    found: Any = storage.read_document(ledger_folder(os.environ), SLUG)
    return found


def lost(self: LedgerClient, slug: str) -> dict[str, Any]:
    raise LedgerUnreachable(LOST)


@pytest.mark.feature("trace-plan-reads-own-rows")
def test_the_trace_gives_its_verdict_cuts_and_follow_ups_while_the_whole_read_fails(
    whole: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    def worker(store: Any, args: argparse.Namespace) -> SimpleNamespace:
        return SimpleNamespace(name=ME, task="plain")

    def folder(slug: str, task: str) -> Path:
        return tmp_path

    def judged(state: dict[str, Any]) -> dict[str, Any]:
        return {"verdict": "pass", "reason": state["phase_intent"]}

    asked = Recorder(answers(0.9, 0.1) | {"covers_0_0": answers(0.0)["piece_0"], "covers_1_0": answers(0.0)["piece_0"]})
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(LedgerClient, "state", lost)
    monkeypatch.setattr(cli, "_worker", worker)
    monkeypatch.setattr(ledger_workspace, "folder", folder)
    monkeypatch.setattr(trace_plan, "decide", asked)
    monkeypatch.setattr(intent, "judged", judged)
    (tmp_path / trace_plan.PLAN).write_text(
        "- walls | doghouse | it shelters the dog\n- a generator | power | it powers a light\n"
    )
    store = MagicMock()
    store.config.return_value = SimpleNamespace(gates={})
    cli.cmd_trace_plan(store, argparse.Namespace(slug=SLUG))
    report = json.loads(capsys.readouterr().out)
    assert (report["verdict"], report["kept"], report["cut"]) == ("pass", ["walls"], ["a generator"])
    assert report["intent"] == {"verdict": "pass", "reason": "Build it."}
    [(state, _, _)] = asked.calls
    assert state["task ids"] == list(TASKS)
    assert [each["id"] for each in state["scope authorizations"]] == ["c1"]
    left: Any = storage.read_document(ledger_folder(os.environ), SLUG)
    texts = [row["text"] for row in left["followups"]]
    assert texts == ["Cut from the plan: a dog bed", "Cut from the plan: a generator"]


@pytest.mark.feature("trace-plan-reads-own-rows")
@pytest.mark.parametrize("task_id", [*TASKS, "missing", ""])
def test_the_narrow_rows_give_the_trace_and_the_plan_check_what_the_whole_ledger_gives(
    whole: dict[str, Any], monkeypatch: pytest.MonkeyPatch, task_id: str
) -> None:
    from scripts.swarm import trace_rows

    monkeypatch.setattr(LedgerClient, "state", lost)
    narrow = trace_rows.document(LedgerClient(), SLUG, task_id)
    traced: Callable[..., Any] = trace_plan.intent
    assert traced(narrow, task_id) == traced(whole, task_id)
    own, held = (next((row for row in doc["tasks"] if row["id"] == task_id), None) for doc in (narrow, whole))
    assert own == held
    assert [row["id"] for row in narrow["tasks"] if "description" in row] == ([task_id] if held else [])
    if own is not None and held is not None:
        assert intent.plan_state(narrow, own, KEPT) == intent.plan_state(whole, held, KEPT)


@pytest.mark.feature("trace-plan-reads-own-rows")
def test_a_shared_slice_and_one_named_after_another_task_are_told_apart(whole: dict[str, Any]) -> None:
    from scripts.swarm import trace_rows

    def chunk(task_id: str) -> tuple[str, str]:
        doc = trace_rows.document(LedgerClient(), SLUG, task_id)
        own = next(row for row in doc["tasks"] if row["id"] == task_id)
        state = intent.plan_state(doc, own, KEPT)
        return state.get("plan_chunk", ""), state.get("shared_slice", "")

    assert chunk("shared")[0] == "- shared: the walls\n" and "shared with tasks twin;" in chunk("shared")[1]
    assert "shared with tasks looser," in chunk("loose")[1]
    assert chunk("named") == ("", "")
    assert chunk("plain") == ("", "")


@pytest.mark.feature("trace-plan-reads-own-rows")
def test_a_ledger_that_cannot_be_read_is_never_taken_for_an_empty_one(whole: dict[str, Any]) -> None:
    from scripts.swarm import trace_rows

    with pytest.raises(LedgerUnreachable, match="^ledger no-such: "):
        trace_rows.document(LedgerClient(), "no-such", "plain")
    with pytest.raises(LedgerUnreachable, match="^ledger no-such: "):
        LedgerClient().listed("no-such", "followups", ("text",))
