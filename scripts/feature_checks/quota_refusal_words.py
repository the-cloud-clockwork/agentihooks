import os
from collections.abc import Callable
from typing import cast
from unittest.mock import patch

from scripts.swarm.capacity import Account
from scripts.swarm.runtime import HerdrRuntime
from scripts.swarm.tick import SpawnError


def check() -> bool:
    runtime = HerdrRuntime(
        accounts=[
            Account("claude", "warned", "OPEN", 0, 5, 5, 3),
            Account("claude", "full", "OPEN", 3, 90, 90, 3),
        ]
    )
    choose = cast(Callable[[str, str, bool, str], tuple[str, str]], getattr(runtime, "_quota_choice"))
    with patch.dict(os.environ, {"AGENTIHOOKS_HANDOFF_WARN_WEEK_PCT": "90", "AGENTIHOOKS_HANDOFF_WEEK_PCT": "98"}):
        try:
            choose("claude", "explicit", True, "eng")
        except SpawnError as refusal:
            return refusal.status == "unavailable" and str(refusal) == (
                "no claude account has placeable quota seats: "
                "claude warned is at its week quota warning; claude full has all places taken (3/3)"
            )
    return False
