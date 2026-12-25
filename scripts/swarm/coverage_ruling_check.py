"""The fresh session check that a ruling of a master or slave clears a low coverage score of the intent check."""

from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch


def coverage_ruling_verdict() -> bool:
    """Whether a coverage ruling of a master or slave clears the low coverage score of the plan it was given on, while
    an engineer's or ci seat's, a missing one and one given on an earlier plan leave the plan refused."""
    from hooks.classifier.result import Answer, DecisionResult
    from scripts.gates import intent

    real, scores = intent.judged, {"aligned": 0.9, "covers": 0.1, "weakens": 0.1}
    pieces = [{"what": "probe", "areas": ["a"], "why": "probe", "kept": True}]

    def decide(state: dict[str, Any], questions: dict[str, Any], purpose: str) -> DecisionResult:
        return DecisionResult({name: Answer("noul", noul=scores[name]) for name in questions}, "probe")

    def judged(state: dict[str, Any]) -> dict[str, Any]:
        return real(state, decide=decide)

    def ruled(by: str, plan: str = "first") -> str:
        task: dict[str, Any] = {"id": "probe", "title": "Probe", "description": "Probe", "comments": []}
        doc = {"overview": "", "phases": [], "tasks": [task]}

        def verdict(home: str, traced: str, at: int) -> str:
            found = {"plan_hash": traced, "pieces": pieces}
            checked = intent.plan_check("probe", doc, "probe", found, "observe", at, home=Path(home))
            return checked["verdict"] if checked else ""

        with TemporaryDirectory() as home, patch.object(intent, "judged", judged):
            before = verdict(home, "first", 1)
            if by:
                task["comments"].append({"id": "c-1", "by": by, "at": 2, "text": "Covered: probe"})
            return f"{before} {verdict(home, plan, 3)} {verdict(home, plan, 4)}"

    master = "master@a1b2c3-0001"
    cleared = [ruled(master), ruled("slave@a1b2c3-0002")]
    refused = [ruled("engineer@a1b2c3-0003"), ruled("ci@a1b2c3-0004"), ruled(""), ruled(master, "changed")]
    return cleared == ["fail pass pass"] * 2 and refused == ["fail fail fail"] * 4
