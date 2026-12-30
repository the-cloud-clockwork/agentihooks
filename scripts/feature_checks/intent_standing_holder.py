import tempfile
from pathlib import Path
from typing import Any
from unittest.mock import patch

from scripts.gates import intent
from scripts.gates.base import Call, Who
from scripts.gates.verdicts import Verdicts
from scripts.inbox import outbox
from scripts.swarm import naming
from scripts.swarm_ledger import storage


def reached() -> bool:
    slug, task, at = "probe", "standing", 1_000_000
    holder = naming.build("engineer", "abcdef", 1)
    successor = naming.build("engineer", "abcdef", 2)
    master = naming.build("master", "abcdef", 3)
    row: dict[str, Any] = {"id": task, "title": "Deliver it", "description": "Deliver it", "claimed_by": holder}
    doc = {"overview": "Delivery", "phases": [], "tasks": [row]}
    traced: dict[str, Any] = {
        "plan_hash": "same-plan",
        "pieces": [{"what": "Deliver it", "areas": ["delivery.py"], "why": "task", "kept": True}],
    }
    call = Call(
        "Bash", {"command": f"agentihooks swarm {slug} done --commit https://github.com/probe/probe/commit/{'a' * 40}"}
    )
    answer = {"verdict": intent.FAIL, "reason": "missing delivery"}

    with (
        tempfile.TemporaryDirectory() as root,
        patch.object(intent, "judged", return_value=answer),
        patch.object(storage, "read_ledger", return_value=doc),
        patch.object(outbox, "post") as messages,
    ):
        home = Path(root)
        state: Any = Verdicts(slug, intent.NAME, home)

        def trace(now: int) -> str | None:
            found = intent.plan_check(slug, doc, task, traced, "enforce", now, home)
            return found["verdict"] if found else None

        def closes(agent: str) -> bool:
            return intent.IntentGate().decide(call, Who(name=agent, swarm=slug, task=task), state).allowed

        if trace(at) != intent.FAIL or closes(holder):
            return False
        row["claimed_by"] = successor
        if not closes(successor) or not messages.called or "trace-plan" not in messages.call_args.args[1].text:
            return False
        answer["verdict"] = intent.UNCHECKED
        if trace(at + 1) != intent.UNCHECKED or not closes(successor):
            return False
        answer["verdict"] = intent.FAIL
        state.clear(task)
        if trace(at + 2) != intent.FAIL or closes(successor):
            return False
        for text in ("Covered: the delivery meets the task", "In scope: the delivery belongs here"):
            row["comments"] = [{"id": "ruling", "by": holder, "at": at + 3, "text": text}]
            if closes(successor):
                return False
            row["comments"][0]["by"] = master
            if not closes(successor):
                return False
        return True
