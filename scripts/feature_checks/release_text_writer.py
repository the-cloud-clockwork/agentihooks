"""Live check that only the swarm, a master and a slave write the message the swarm sends when a task is released, asked
of the installed ledger."""

from typing import Any, cast

from scripts.feature_checks import op_context_typed

CODE = "a1b2c3-0001"
RELEASE = {"id": "probe", "address": f"engineer@{CODE}", "text": "probe"}
WRITERS = ("swarm", f"master@{CODE}", f"slave@{CODE}")
OTHERS = (f"engineer@{CODE}", f"ci@{CODE}", f"planner@{CODE}")


def kept() -> bool:
    """Whether the ledger takes the release message from the swarm, a master and a slave, and refuses it from anyone
    else by the name of the field."""
    return not any(map(_refusal, WRITERS)) and all("pending_release" in _refusal(by) for by in OTHERS)


def _refusal(by: str) -> str:
    """What the ledger answers a task update of ``by`` that sets the release message, empty when it takes it."""
    op_context_typed.importable()
    from scripts.swarm_ledger import ledger_core

    op = {"op": "task_update", "id": "probe", "by": by, "item": "tasks/probe", "fields": {"pending_release": RELEASE}}
    try:
        cast(Any, ledger_core).check_body({"ops": [op]})
    except ValueError as error:
        return str(error)
    return ""
