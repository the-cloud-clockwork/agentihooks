"""Live check that a task set command naming one proof field keeps the others saved and that a whole proof replaces
them, asked of the installed ledger over one task held in memory. Nothing is sent."""

from contextlib import redirect_stdout
from io import StringIO
from typing import Any
from unittest.mock import MagicMock, patch

from scripts.feature_checks import op_context_typed
from scripts.swarm import naming

HOLDER = naming.build("engineer", "abcdef", 1)
SAVED = {"output": "o", "evidence": "e"}


def kept() -> bool:
    return [_proof("proof.command=c"), _proof('proof={"command":"c"}')] == [{**SAVED, "command": "c"}, {"command": "c"}]


def _proof(value: str) -> dict[str, str]:
    """The proof the task holds once the command wrote ``value`` over the saved one."""
    op_context_typed.importable()
    from scripts.swarm_ledger import ledger, ledger_tasks

    task: dict[str, Any] = {"id": "probe", "lane": "eng", "kind": "ops", "state": "claimed", "claimed_by": HOLDER}
    task["proof"] = dict(SAVED)
    ctx = MagicMock(at=1, slug="probe", meta={"members": {}}, refused=[])

    def send(_: Any, kind: str, /, **fields: Any) -> None:
        op: dict[str, Any] = {"op": kind, "id": "u1", "by": HOLDER, **fields}
        ledger_tasks.check(op)
        ledger_tasks.apply({"phases": [], "tasks": [task]}, op, ctx)

    args = ledger.build_parser().parse_args(["--slug", "probe", "--as", HOLDER, "task", "set", "probe", value])
    with patch.object(ledger, "send", send), redirect_stdout(StringIO()):
        ledger.cmd_task(args)
    return task["proof"]
