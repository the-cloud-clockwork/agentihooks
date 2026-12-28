"""Live check that the ledger closes a troubleshoot task as refuted on the word of a judge who does not hold it and on no
other, asked of the installed ledger over one task held in memory."""

from typing import Any
from unittest.mock import MagicMock

from scripts.feature_checks import op_context_typed

HOLDER, SLAVE = "engineer@a1b2c3-0001", "slave@a1b2c3-0002"
LINK = "https://github.com/o/r/issues/7"


def recorded() -> bool:
    """Whether the close is refused on the holder's own comment and on a judge the write names itself, and stores the
    slave whose comment refutes the cause with the same link."""
    return [_judge(HOLDER), _judge(SLAVE, judged_by=SLAVE), _judge(SLAVE)] == ["", "", SLAVE]


def _judge(by: str, **sent: str) -> str:
    """The judge stored once the holder closes a task ``by`` commented on, empty when the close is refused."""
    op_context_typed.importable()
    from scripts.swarm_ledger import ledger_tasks

    said = {"id": "c1", "by": by, "at": 1, "text": f"Cause refuted: {LINK}"}
    task: dict[str, Any] = {"id": "probe", "lane": "eng", "kind": "troubleshoot", "state": "claimed"}
    task |= {"claimed_by": HOLDER, "comments": [said]}
    proof = {"refuted": "probe", "evidence": LINK, **sent}
    op = {"op": "task_update", "id": "u1", "by": HOLDER, "item": "tasks/probe"}
    ctx = MagicMock(at=1, slug="probe", meta={"members": {}}, refused=[])
    ledger_tasks.apply({"phases": [], "tasks": [task]}, {**op, "fields": {"state": "done", "proof": proof}}, ctx)
    kept: dict[str, str] = task.get("proof", {})
    return kept.get("judged_by", "")
