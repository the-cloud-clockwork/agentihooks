"""Live check that the hub's refusal of a start names a lane that allows no fitting harness, and an account seat only when
the hive is full, over one hive held in memory. It runs in a process of its own, so no service that loads the registered
checks reaches the hub admission."""

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock, patch

SECONDS, NOW, HIVE = 60, 1_000_000, "probe"
FULL = "no free account seat on the asking hive"


def _answer(agent: str, required: str, busy: bool = False) -> str:
    """Why the hive, with one Claude and one Codex account, both full when ``busy``, gets no start of a task that
    requires a harness on a lane set to ``agent``; empty when it does."""
    from scripts.hive import registry
    from scripts.hub.admission import Admission
    from scripts.swarm import offer_quota
    from scripts.swarm.store import SwarmConfig

    slots = [{"harness": name, "account": name, "cap": 1} for name in ("claude", "codex")]
    holders = {"holder": {"hive": HIVE, "expires_ms": NOW + 1}} if busy else {}
    entry = SimpleNamespace(value=json.dumps({"holders": holders, "hives": {}}))
    store, bucket = Mock(), Mock()
    store.config.return_value = SwarmConfig("probe", "probe", 1, 1, lanes={"eng": {"agent": agent}})
    bucket.get.return_value = entry
    admission: Any = Admission(store, Mock(), Mock(), clock=lambda: NOW)
    admission.seats = Mock(return_value=bucket)
    with (
        patch.object(registry, "show", return_value={"slots": slots}),
        patch.object(offer_quota.plugins, "claude_only", return_value=False),
    ):
        return admission._seatless("probe", {"hive": HIVE, "lane": "eng"}, {"requires_harness": required})


def probe() -> bool:
    """Whether a Claude lane refuses a Codex task by naming itself and both harnesses and no seat, a full account is
    still called full, and a start that fits is not refused."""
    refused = _answer("claude", "codex")
    named = all(word in refused for word in ("lane eng", "claude", "codex")) and "seat" not in refused
    return named and [
        _answer("claude", "claude", busy=True),
        _answer("auto", "codex", busy=True),
        _answer("claude", "claude"),
        _answer("auto", "codex"),
    ] == [FULL, FULL, "", ""]


def holds() -> bool:
    """The probe, run in its own process."""
    command = [sys.executable, "-m", "scripts.feature_checks.lane_refusal_words"]
    root = Path(__file__).resolve().parents[2]
    return subprocess.run(command, cwd=root, capture_output=True, timeout=SECONDS).returncode == 0


if __name__ == "__main__":
    sys.exit(0 if probe() else 1)
