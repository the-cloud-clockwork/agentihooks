"""Live check that the message delivering held scope names who wrote each piece, played by the installed ledger and tick
step over one task held in memory. Nothing is sent."""

from importlib import import_module
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock, Mock

from scripts.feature_checks import op_context_typed
from scripts.swarm import naming

HOLDER, WRITER = naming.build("engineer", "abcdef", 1), naming.build("engineer", "abcdef", 2)
PLAIN, WIDER = "a piece held before writers were stored", "a wider probe"
FORGED = {"by": naming.OPERATOR, "text": WIDER}


def named() -> bool:
    """Whether a piece an agent adds, by a new description or by the held list under another name, arrives behind that
    agent's name, and a plain piece already held arrives as it is."""
    expected = [f"- {PLAIN}", f"- {WRITER} wrote: {WIDER}"]
    writes: list[dict[str, Any]] = [{"description": WIDER}, {"pending_scope": [PLAIN, FORGED]}]
    return all(_delivered(fields) == [expected] for fields in writes)


def _delivered(fields: dict[str, Any]) -> list[list[str]]:
    """The lines under the heading of every message one pass sends once the agent wrote the fields."""
    op_context_typed.importable()
    from scripts.swarm_ledger import ledger_core, ledger_tasks
    from scripts.tick import registry
    from scripts.tick.deadline import Deadline

    import_module("scripts.tick.steps.pending_scope")
    steps: dict[str, Any] = {step.name: step for step in registry.steps()}
    held: dict[str, Any] = {"id": "probe", "state": "pr", "claimed_by": HOLDER, "pending_scope": [PLAIN]}
    doc: dict[str, Any] = {"phases": [], "tasks": [held]}
    ctx, inbox = MagicMock(at=1, slug="probe", meta={"members": {}}, refused=[]), Mock()

    def write(by: str, sent: dict[str, Any], guard: dict[str, Any]) -> dict[str, Any]:
        op = {"op": "task_update", "id": "probe", "by": by, "item": "tasks/probe", "fields": sent, "if_match": guard}
        cast(Any, ledger_core).check_body({"ops": [op]})
        ledger_tasks.apply(doc, op, ctx)
        return held

    def update(_: str, sent: dict[str, Any], *, if_match: dict[str, Any], deadline: Deadline) -> dict[str, Any]:
        return write("swarm", sent, if_match)

    write(WRITER, fields, {})
    state: dict[str, Any] = {
        "tools": SimpleNamespace(ledger=SimpleNamespace(update_task=update), inbox=inbox),
        "deadline": Deadline.after(60),
        "slug": "probe",
        "doc": doc,
        "view": Mock(return_value=None),
        "box": {},
    }
    steps["deliver pending scope"].call(None, state.__getitem__)
    return [call.args[1].split("\n")[1:] for call in inbox.send.call_args_list]
