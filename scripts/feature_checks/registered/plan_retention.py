from typing import Any
from unittest.mock import patch

from scripts.plans import retention
from scripts.swarm_ledger import plan_ranges


def check() -> bool:
    text = "# Plan\n<!-- slice: first -->\n## First\nKeep this.\n<!-- slice: second -->\n## Second\nKeep that too.\n"
    first = "# Revision\n<!-- slice: first -->\n## First\nKeep this.\n"
    folded = first + "<!-- fold: second -> first -->\n### Second\nKeep that too.\n"
    phase = {"id": "build", "plan": "plans/original"}
    doc: dict[str, Any] = {
        "plans": [{"id": "original", "title": "Plan", "artifact": "https://ledger/artifacts/proof/original"}],
        "phases": [phase],
        "tasks": [{"phase": "build", "plan_slice": "first"}],
    }
    with patch.object(plan_ranges, "stored_text", return_value=text):
        dropped = retention.revision_refusal(doc, first, "Revision", ["build"], "operator")
        folded_ok = retention.revision_refusal(doc, folded, "Revision", ["build"], "operator") == ""
        uncovered = retention.phase_refusal(doc, phase, "operator")
        doc["tasks"].append({"phase": "build", "plan_slice": "second"})
        covered = retention.phase_refusal(doc, phase, "operator") == ""
    return "second" in dropped and folded_ok and "second" in uncovered and covered
