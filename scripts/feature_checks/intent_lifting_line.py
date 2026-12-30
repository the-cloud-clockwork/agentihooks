"""Live check that a refused close names the line that lifts its finding, and that a scope line held on a task landed by a
commit arrives, played by the installed code over a made up home and ledger. Nothing is sent and GitHub is not asked."""

import tempfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock, patch

from scripts.swarm import naming

SLUG, TASK = "probe", "t-probe"
AGENT = naming.build("engineer", "abcdef", 1)
COMMIT = f"https://github.com/probe/probe/commit/{'0' * 40}"
PIECE = {"what": "a probe", "areas": ["probe.py"], "why": "a probe", "kept": True}
CLEAR = {"aligned": 0.9, "covers": 0.9, "weakens": 0.1}
LINES = ("In scope:", "Covered:")


def _named(**found: float) -> list[str]:
    """The lines the refused close of a plan names once the classifier scored it as ``found``."""
    from hooks.classifier.result import Answer, DecisionResult
    from scripts.gates import intent
    from scripts.gates.base import Call, Who
    from scripts.gates.verdicts import Verdicts

    real = intent.judged
    scores = {**CLEAR, **found}
    task: dict[str, Any] = {
        "id": TASK,
        "title": "a probe",
        "description": "a probe",
        "claimed_by": AGENT,
        "comments": [],
    }
    doc: dict[str, Any] = {"overview": "a probe", "phases": [], "tasks": [task]}

    def decide(state: dict[str, Any], questions: dict[str, Any], purpose: str) -> DecisionResult:
        return DecisionResult({name: Answer("noul", noul=scores[name]) for name in questions}, "probe")

    def judged(state: dict[str, Any]) -> dict[str, Any]:
        return real(state, decide=decide)

    with tempfile.TemporaryDirectory() as root, patch.object(intent, "judged", judged):
        home = Path(root)
        intent.plan_check(SLUG, doc, TASK, {"plan_hash": "h1", "pieces": [PIECE]}, "enforce", 1, home=home)
        call = Call("Bash", {"command": f"agentihooks swarm {SLUG} done --commit {COMMIT}"})
        who = Who(name=AGENT, swarm=SLUG, task=TASK)
        refused = intent.IntentGate().decide(call, who, Verdicts(SLUG, intent.NAME, home))
    return [line for line in LINES if not refused.allowed and line in refused.reason]


def _arrives(link: str) -> bool:
    """Whether one pass sends the line held on a task with ``link`` while the checks of that link read as nothing."""
    from importlib import import_module

    from scripts.tick import registry
    from scripts.tick.deadline import Deadline

    import_module("scripts.tick.steps.pending_scope")
    steps: dict[str, Any] = {step.name: step for step in registry.steps()}
    held = {"c1": {"by": naming.OPERATOR, "text": "In scope: a probe"}}
    task = {"id": TASK, "state": "pr", "pr_url": link, "claimed_by": AGENT, "pending_comments": held}
    sent = Mock()

    def update(task_id: str, fields: dict[str, Any], **_: Any) -> dict[str, Any]:
        return fields

    state: dict[str, Any] = {
        "tools": SimpleNamespace(ledger=SimpleNamespace(update_task=update), inbox=sent),
        "deadline": Deadline.after(60),
        "slug": SLUG,
        "doc": {"tasks": [task]},
        "view": Mock(return_value=None),
        "box": {},
    }
    steps["deliver pending scope"].call(None, state.__getitem__)
    return bool(sent.send.called)


def named() -> bool:
    """Whether added scope asks for the scope line, missing work and a weakened phase for the covered line, both kinds
    for both, and a held line arrives on a commit link and waits on a pull request that could not be read."""
    scope, covered = ([line] for line in LINES)
    return (
        _named(aligned=0.1) == scope
        and _named(covers=0.1) == covered
        and _named(weakens=0.9) == covered
        and _named(aligned=0.1, covers=0.1) == [*scope, *covered]
        and _arrives(COMMIT)
        and not _arrives("https://github.com/probe/probe/pull/1")
    )
