"""Live check that the installed flake budget raises no test that a direct landing on dev changed after its retries."""

from __future__ import annotations

import subprocess
from typing import Any, cast
from unittest.mock import Mock, patch

TEST = "tests/test_probe.py::test_probe"
BEFORE, LANDED, AFTER = "2026-10-22T00:00:00Z", "2026-10-23T12:00:00Z", "2026-10-24T00:00:00Z"
NOW_MS = 1_791_700_000_000


def _raised(retried: str) -> int:
    """How many follow ups a refresh files for one test that passed on a retry in two runs created at that time."""
    from scripts.ci_budget import flakes
    from scripts.swarm.store import SwarmConfig

    answers = {"commits/fix/pulls": "", "commits/fix": LANDED, "actions/runs/1": retried, "actions/runs/2": retried}

    def ask(command: list[str], **options: object) -> subprocess.CompletedProcess[str]:
        endpoint = command[2].removeprefix("repos/{owner}/{repo}/")
        return subprocess.CompletedProcess(command, 0, answers.get(endpoint, "fix"), "")

    ledger: Any = Mock()
    store: Any = Mock(redis=Mock(get=Mock(return_value=None), exists=Mock(return_value=0)))
    found = {"over_budget": [{"test": TEST, "runs": ["1", "2"]}]}
    with patch.object(flakes, "read_budget", Mock(return_value=found)):
        cast(Any, flakes).refresh("probe", SwarmConfig("probe", "/gone", 1, 0), store, ledger, NOW_MS, ask)
    return ledger.followup.call_count


def settled() -> bool:
    """Whether two retries before a direct landing raise nothing and two after it raise the test once."""
    return _raised(BEFORE) == 0 and _raised(AFTER) == 1
