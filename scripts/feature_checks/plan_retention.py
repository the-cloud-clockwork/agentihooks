from argparse import Namespace
from copy import deepcopy
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock, patch

from scripts.gates import base
from scripts.plans import ingest, retention
from scripts.swarm_ledger import ledger, ledger_agent_ops, ledger_core, ledger_publish, plan_ranges, plan_read

agent_ops: Any = ledger_agent_ops


def publication(doc: dict[str, Any], text: str) -> bool:
    args = Namespace(task="", phase="build", path="proof.md", slug="proof", title="Revision", repo="", name="operator")

    def read_text(encoding: str) -> str:
        assert encoding == "utf-8"
        return text

    with (
        patch.object(ledger, "Path", return_value=SimpleNamespace(read_text=read_text)),
        patch.object(ledger, "call", return_value=doc),
        patch.object(ledger_publish, "publish", side_effect=AssertionError("publication reached")),
    ):
        try:
            ledger.cmd_publish_plan(args)
        except SystemExit as exc:
            return "second" in str(exc)
        except AssertionError:
            return False
    return False


def ingestion(doc: dict[str, Any], text: str) -> bool:
    args = Namespace(ledger="proof", path="-", dry_run=True)
    normalized = SimpleNamespace(markdown=text, title="Revision", content={"phases": [{"id": "build"}]})

    def resource(slug: str, key: str, *, collection: bool) -> list[dict[str, Any]]:
        assert slug == "proof" and collection
        return doc.get(key, [])

    with (
        patch.object(base.Who, "from_env", return_value=SimpleNamespace(name="operator", swarm="proof")),
        patch.object(ingest, "author", return_value=SimpleNamespace(name="operator", seat=False)),
        patch.object(ingest, "read_plan", return_value=text.encode()),
        patch.object(ingest, "normalize", return_value=normalized),
        patch.object(ingest, "entries", return_value=[{"phase": "build"}]),
        patch.object(ingest, "batch", return_value=[]),
        patch.object(ledger, "resource", side_effect=resource),
    ):
        try:
            ingest.ingest(args, {})
        except ingest.IngestError as exc:
            return "second" in str(exc)
    return False


def closure(doc: dict[str, Any], operator: bool) -> bool:
    doc = deepcopy(doc)
    context: Any = SimpleNamespace(refused=[], stamp=Mock(), record=Mock(), slug="proof")
    path = "phases/build/done"
    if operator:
        refused = bool(ledger_core.apply_changes(doc, [{"path": path, "value": True}], context))
    else:
        refused = not agent_ops._set(doc, {"path": path, "value": True, "by": "operator", "id": "proof"}, context)
    return refused and "second" in str(context.refused) and not doc["phases"][0]["done"]


def phase_slices() -> bool:
    text = "# Plan\n## first\nKeep first.\n## second\nKeep second.\n"
    phases = [
        {"id": "build", "plan": "plans/original", "plan_ref": {"lines": "2-3"}},
        {"id": "verify", "plan": "plans/original", "plan_ref": {"lines": "4-5"}},
    ]
    doc: dict[str, Any] = {
        "plans": [{"id": "original", "artifact": "https://ledger/artifacts/proof/original"}],
        "phases": phases,
        "slices": [
            {"id": "original.first", "phase": "phases/build", "anchor": "first"},
            {"id": "original.second", "phase": "phases/verify", "anchor": "second"},
        ],
        "tasks": [
            {"phase": "build", "slice": "slices/original.first"},
            {"phase": "verify", "slice": "slices/original.second"},
        ],
    }
    with patch.object(plan_ranges, "stored_text", return_value=text):
        covered = all(retention.phase_refusal(doc, phase, "operator") == "" for phase in phases)
        doc["tasks"].pop(0)
        missing = retention.phase_refusal(doc, phases[0], "operator")
        sibling = retention.phase_refusal(doc, phases[1], "operator")
    return covered and missing == "phase build has uncovered plan slices: first" and sibling == ""


def keeps_slices() -> bool:
    context = "## C.1 Context\nKeep this context.\n"
    text = f"# Plan\n{context}## Build\n<!-- slice: first -->\n### First\nSee C.1.\n<!-- slice: second -->\n### Second\nKeep that too.\n"
    first = f"# Revision\n{context}## Build\n<!-- slice: first -->\n### First\nSee C.1.\n"
    folded = first + "<!-- fold: second -> first -->\n#### Second\nKeep that too.\n"
    phase: dict[str, Any] = {
        "id": "build",
        "title": "Build",
        "plan": "plans/original",
        "plan_ref": {"artifact": "https://ledger/artifacts/proof/original", "lines": "4-10"},
        "done": False,
        "comments": [],
    }
    doc: dict[str, Any] = {
        "plans": [{"id": "original", "title": "Plan", "artifact": "https://ledger/artifacts/proof/original"}],
        "phases": [phase],
        "tasks": [{"id": "first", "phase": "build", "plan_slice": "first", "plan_lines": "5-7"}],
    }
    with patch.object(plan_ranges, "stored_text", return_value=text):
        dropped = retention.revision_refusal(doc, first, "Revision", ["build"], "operator")
        folded_ok = retention.revision_refusal(doc, folded, "Revision", ["build"], "operator") == ""
        enforced = publication(doc, first) and ingestion(doc, first) and closure(doc, False) and closure(doc, True)
        named = "- C.1 Context" in plan_read.read(doc, "proof", "first", None)
        section = plan_read.read(doc, "proof", "first", None, section_number="C.1") == context
        doc["tasks"].append({"phase": "build", "plan_slice": "second"})
        covered = retention.phase_refusal(doc, phase, "operator") == ""
    return "second" in dropped and folded_ok and enforced and covered and named and section and phase_slices()
