"""The fresh session checks that a ruling of a master or slave clears a low coverage score of the intent check and
lifts its finding that a plan may weaken the phase."""

from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch

MASTER, SLAVE = "master@a1b2c3-0001", "slave@a1b2c3-0002"
ENGINEER, CI = "engineer@a1b2c3-0003", "ci@a1b2c3-0004"
CLEARED, REFUSED = "fail pass pass", "fail fail fail"


def _ruled(scores: dict[str, float], by: str, plan: str = "first", text: str = "probe", area: str = "a") -> str:
    """The verdicts of a plan over ``area`` before a Covered line ``by`` a writer, after it on ``plan``, and again."""
    from hooks.classifier.result import Answer, DecisionResult
    from scripts.gates import intent

    real = intent.judged
    pieces = [{"what": "probe", "areas": [area], "why": "probe", "kept": True}]
    task: dict[str, Any] = {"id": "probe", "title": "Probe", "description": "Probe", "comments": []}
    doc = {"overview": "", "phases": [], "tasks": [task]}

    def decide(state: dict[str, Any], questions: dict[str, Any], purpose: str) -> DecisionResult:
        return DecisionResult({name: Answer("noul", noul=scores[name]) for name in questions}, "probe")

    def judged(state: dict[str, Any]) -> dict[str, Any]:
        return real(state, decide=decide)

    def verdict(home: str, traced: str, at: int) -> str:
        found = {"plan_hash": traced, "pieces": pieces}
        checked = intent.plan_check("probe", doc, "probe", found, "observe", at, home=Path(home))
        return checked["verdict"] if checked else ""

    with TemporaryDirectory() as home, patch.object(intent, "judged", judged):
        before = verdict(home, "first", 1)
        if by:
            task["comments"].append({"id": "c-1", "by": by, "at": 2, "text": f"Covered: {text}"})
        return f"{before} {verdict(home, plan, 3)} {verdict(home, plan, 4)}"


def coverage_ruling_verdict() -> bool:
    """Whether a coverage ruling of a master or slave clears the low coverage score of the plan it was given on, while
    an engineer's or ci seat's, a missing one and one given on an earlier plan leave the plan refused."""
    low = {"aligned": 0.9, "covers": 0.1, "weakens": 0.1}
    cleared = [_ruled(low, MASTER), _ruled(low, SLAVE)]
    refused = [_ruled(low, ENGINEER), _ruled(low, CI), _ruled(low, ""), _ruled(low, MASTER, "changed")]
    return cleared == [CLEARED] * 2 and refused == [REFUSED] * 4


def weaken_ruling_verdict() -> bool:
    """Whether a coverage ruling of a master or slave lifts the fault that the plan it was given on may weaken its
    phase, on a plan that touches the gates only when it names the fault, while an engineer's or ci seat's, a missing
    one and one given on an earlier plan leave the plan refused."""
    weak, gate = {"aligned": 0.9, "covers": 0.9, "weakens": 0.7}, "scripts/gates/intent.py"
    lifted = [
        _ruled(weak, MASTER),
        _ruled(weak, SLAVE),
        _ruled(weak, MASTER, text="it weakens nothing", area=gate),
    ]
    refused = [
        _ruled(weak, ENGINEER),
        _ruled(weak, CI),
        _ruled(weak, ""),
        _ruled(weak, MASTER, "changed"),
        _ruled(weak, MASTER, area=gate),
        _ruled(weak, ENGINEER, text="it weakens nothing", area=gate),
    ]
    return lifted == [CLEARED] * 3 and refused == [REFUSED] * 6
