import json
from collections.abc import Callable
from copy import deepcopy
from email.message import Message
from io import BytesIO
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock, patch

from scripts.feature_checks import op_context_typed
from scripts.swarm import naming

HOLDER = naming.build("engineer", "a1b2c3", 1)
WRITER = naming.build("slave", "a1b2c3", 2)


def refused() -> bool:
    for in_process in (False, True):
        status, answer, unchanged = _answer(None, in_process)
        error = answer.get("error", {})
        message = error.get("message", "")
        storage = [
            _answer(OSError("Store unavailable"), in_process),
            _answer(ValueError("Invalid stored task"), in_process),
        ]
        if not (
            status == 409
            and error.get("code") == "operation_refused"
            and "only a slave agent claims it" in message
            and HOLDER in message
            and unchanged
            and all(
                code == 500 and body.get("error", {}).get("code") == "storage_error" and kept
                for code, body, kept in storage
            )
        ):
            return False
    return True


def _answer(failure: Exception | None, in_process: bool = False) -> tuple[int, dict[str, Any], bool]:
    op_context_typed.importable()
    from scripts.swarm_ledger import ledger_core
    from scripts.swarm_ledger.api import resources, routes

    task = {"id": "probe", "kind": "ops", "lane": "eng", "state": "claimed", "claimed_by": HOLDER}
    doc: dict[str, Any] = {
        "tasks": [deepcopy(task)],
        "phases": [],
        "_meta": {"rev": 0, "stamps": {}, "members": {}, "warnings": []},
    }

    def apply(slug: str, *, ops: list[dict[str, Any]], gate: Any, **kwargs: Any) -> tuple[dict[str, Any], list[str]]:
        if failure is not None:
            raise failure
        working = deepcopy(doc)
        ctx = ledger_core.Context(working["_meta"], 1, slug)
        rejected = [op["id"] for op in ops if not gate.apply(working, op, ctx, ledger_core.apply_op)]
        doc.clear()
        doc.update(working)
        return doc, rejected

    def execute(state: dict[str, Any], op: dict[str, Any], ctx: Any, apply_op: Callable[..., bool]) -> bool:
        return apply_op(state, op, ctx)

    services = MagicMock()
    services.policy.allowed_hosts = {"probe"}
    services.policy.max_body = 10000
    services.repository.current.return_value = SimpleNamespace(state=doc)
    services.repository.apply_ops.side_effect = apply
    services.ledger.core = ledger_core
    services.ledger.authority.caller.return_value = ""
    services.ledger.authority.refusal.return_value = ""
    services.ledger.write_gate.return_value.apply.side_effect = execute
    operation = {
        "op": "task_update",
        "id": "lane-update",
        "item": "tasks/probe",
        "by": WRITER,
        "fields": {"lane": "slave"},
    }
    payload = {
        "operation_id": "lane-update",
        "ops": [operation],
        "guards": {"tasks/probe": cast(Any, resources).resource_revision(doc, "tasks/probe")},
    }
    encoded = json.dumps(payload).encode()
    headers = Message()
    headers["Host"] = "probe"
    headers["Content-Type"] = "application/json"
    headers["Content-Length"] = str(len(encoded))
    handler = MagicMock(
        command="POST", path="/api/v1/ledgers/probe/operations", headers=headers, rfile=BytesIO(encoded)
    )
    if in_process:
        from scripts.tick.adapters import database_ledger

        exchange = database_ledger.Exchange(handler.command, handler.path, headers, handler.rfile)
        with patch.object(database_ledger.logging.getLogger(database_ledger.__name__), "exception"):
            status, text = database_ledger.answer(services, exchange, "probe", "operations")
    else:
        with patch.object(routes.logging.getLogger(routes.__name__), "exception"):
            routes.handle(handler, services)
        status, text, _ = handler.send.call_args.args
    return status, json.loads(text), doc["tasks"] == [task]
