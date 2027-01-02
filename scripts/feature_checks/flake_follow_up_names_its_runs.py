import json
import subprocess
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock, patch

from scripts.ci_budget import defects, flakes
from scripts.swarm import lab_control
from scripts.swarm.ledger_client import LedgerClient
from scripts.swarm.store import SwarmConfig
from scripts.swarm_ledger import ledger_agent_ops
from scripts.swarm_ledger.api import schemas
from scripts.swarm_ledger.api.errors import APIError

TEST = "tests/test_probe.py::test_probe"
URL = "https://github.com/the-cloud-clockwork/agentihooks/actions/runs/31"
AT = "2027-01-02T18:00:00Z"
LATER = "2027-01-02T19:00:00Z"


def check() -> bool:
    doc: dict[str, Any] = {}
    ledger = LedgerClient(service=True)
    ctx: Any = SimpleNamespace(meta={}, refused=[], at=1, record=Mock())

    def save(slug: str, ops: list[dict[str, Any]]) -> dict[str, Any]:
        for op in ops:
            cast(Any, schemas).validate(cast(Any, schemas).operation_schema(op["op"]), op)
            ledger_agent_ops.check(op)
            ledger_agent_ops.apply(doc, op, ctx)
        return {}

    def run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        endpoint = command[2]
        result = "fixed" if "/commits?" in endpoint else "2027-01-02T17:00:00Z"
        if "/actions/runs/" in endpoint:
            result = json.dumps({"created_at": AT, "html_url": URL})
        return subprocess.CompletedProcess(command, 0, result)

    test = {"test": TEST, "runs": ["31"], "reports": [{"run": "31", "errors": ["Timeout after 60 seconds\ntrace"]}]}
    found = {"over_budget": [], "retried": [test]}
    lab = [{"test": TEST, "run": "unit-new", "at": LATER}]
    store = Mock(redis=Mock(get=Mock(return_value=None), exists=Mock(return_value=0)))
    config = SwarmConfig("proof", "the-cloud-clockwork/agentihooks", 1, 0, lab_url="https://lab.invalid")
    try:
        with (
            patch.object(flakes, "read_budget", return_value=found),
            patch.object(lab_control, "flakes", return_value=lab),
            patch.object(ledger, "_call", save),
        ):
            cast(Any, flakes).refresh("proof", config, store, ledger, defects.REFRESH_MS, run=run)
        items = doc.get("followups", [])
        return len(items) == 1 and items[0].get("runs") == {
            "attempts": [
                {"source": "lab", "run": "unit-new", "url": "none", "at": LATER, "message": "none"},
                {"source": "actions", "run": "31", "url": URL, "at": AT, "message": "Timeout after 60 seconds"},
            ],
            "omitted": 0,
        }
    except (APIError, ValueError, KeyError, TypeError):
        return False
