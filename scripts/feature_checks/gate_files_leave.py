"""Live check that the hive beat's pass removes the gate files of ended calls and done tasks and keeps an open task's
budget, asked of the installed code over a gate folder of its own."""

import os
import tempfile
import time
from pathlib import Path
from typing import Any
from unittest.mock import patch

SLUG = "probe"
STATES = [{"id": "closed", "state": "done"}, {"id": "running", "state": "claimed"}]


def cleaned() -> bool:
    """Whether the ended call and the done task leave while the open task keeps its count."""
    from scripts.gates import spent_files
    from scripts.gates.budget import Budget
    from scripts.gates.subagents import SubagentBudget

    budget: Any = Budget(SLUG, SubagentBudget.name)
    with (
        tempfile.TemporaryDirectory() as root,
        patch("scripts.gates.log.swarm_home", return_value=Path(root)),
        patch("scripts.swarm.ledger_client.LedgerClient.tasks_where", return_value=STATES),
    ):
        old = time.time() - 2 * spent_files.TASK_KEPT_S
        for task in ("closed", "running"):
            budget.spend(task, "launches", 1, task)
            count = budget.path(task, "launches")
            for path in (count, count.parent, budget.call_path(task)):
                os.utime(path, (old, old))
        spent_files.clean(SLUG, time.time())
        calls = [budget.call_path(task).exists() for task in ("closed", "running")]
        return [budget.spent(task, "launches") for task in ("closed", "running")] == [0, 1] and not any(calls)
