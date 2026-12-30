"""Live check that a direct landing with a standing intent finding goes to its judge after two landed repairs, played by
the installed code over a home and a store made up for it. Nothing is sent and GitHub is not asked."""

import tempfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

SLUG, TASK = "probe", "t-probe"
AGENT, OTHER, MASTER = "engineer@abcdef-0001", "engineer@abcdef-0003", "master@abcdef-0002"
COMMITS = [f"https://github.com/probe/probe/commit/{digit * 40}" for digit in "123"]
PIECE = {"what": "a probe", "areas": ["probe.py"], "why": "a probe", "kept": True}
TRACED: dict[str, Any] = {"plan_hash": "h1", "pieces": [PIECE]}
FAILED = {"verdict": "fail", "reason": "a probe", "weakened": True}


def _comment(by: str, text: str, at: int) -> dict[str, Any]:
    return {"id": f"c{at}", "by": by, "text": text, "at": at}


def settled() -> bool:
    """Whether a landing and its repairs refuse the close, one question goes to the master seat after the second repair
    and none before it, the word of the agent or of another engineer closes nothing, and the word of a master closes
    the task."""
    from scripts.gates import intent, intent_judge, plan_verdicts
    from scripts.gates.base import Call, Who
    from scripts.gates.verdicts import Verdicts
    from scripts.inbox import outbox
    from scripts.swarm import ledger_events

    comments: list[dict[str, Any]] = []
    sent: list[Any] = []
    store = SimpleNamespace(redis=MagicMock(), agents_named=_nobody)
    who = Who(name=AGENT, swarm=SLUG, task=TASK)

    def post(inbox: Any, message: Any) -> None:
        sent.append(message.address)

    def trace(at: int) -> bool:
        row = {"id": TASK, "title": "a probe", "description": "a probe", "claimed_by": AGENT, "comments": comments}
        doc: dict[str, Any] = {"overview": "a probe", "phases": [], "tasks": [row]}
        checked = intent.plan_check(SLUG, doc, TASK, TRACED, "coach", at)
        found = intent_judge.settle(store, doc, who, checked, at)
        return found is not None and found["verdict"] == intent.PASS

    def closes(commit: str) -> bool:
        call = Call("Bash", {"command": f"agentihooks swarm {SLUG} done --commit {commit}"})
        return intent.IntentGate().decide(call, who, Verdicts(SLUG, intent.NAME), "coach").allowed

    with (
        tempfile.TemporaryDirectory() as root,
        patch.object(Path, "home", return_value=Path(root)),
        patch.object(plan_verdicts, "_store", return_value=_memory()),
        patch.object(intent, "judged", return_value=FAILED),
        patch.object(ledger_events, "landed", return_value=f"a probe; task {TASK}"),
        patch.object(outbox, "post", post),
    ):
        landing, repair, last = COMMITS
        early = [trace(1), closes(landing), closes(repair)]
        comments.append(_comment(AGENT, "Answer: a probe", 2))
        early += [trace(3), bool(sent), closes(last), trace(4)]
        comments += [_comment(AGENT, "Intent met: a probe", 5), _comment(OTHER, "Intent met: a probe", 6)]
        early += [trace(7), closes(last)]
        comments.append(_comment(MASTER, "Intent met: a probe", 8))
        return not any(early) and trace(9) and closes(last) and sent == [f"master@{SLUG}"]


def _nobody(slug: str, names: list[str]) -> list[Any]:
    return []


def _memory() -> Any:
    """A store that keeps its keys in this process."""
    kept: dict[str, str] = {}

    def put(name: str, value: str, ex: int) -> None:
        kept[name] = value

    def key(*parts: str) -> str:
        return ":".join(parts)

    return SimpleNamespace(key=key, redis=SimpleNamespace(set=put, get=kept.get))
