"""Live check that an intent verdict goes from the tick's machine to the gate on the hive that runs the agent, played by
the installed code over marks held in memory and two made up homes."""

import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock, patch

from scripts.feature_checks.quiet_flag_hives import _Marks  # pyright: ignore[reportPrivateUsage]

SLUG, AGENT, HEAD = "probe", "engineer@abcdef-0001", "0123456789abcdef"
URL = "https://github.com/probe/probe/pull/1"
MINUTE_MS = 60_000
TASK: dict[str, Any] = {"id": "t1", "state": "pr", "claimed_by": AGENT, "pr_url": URL}


def _recorded(root: Path, seen_ago_ms: int, head: str) -> bool:
    """Whether the gate on the hive lets a merge through and records that the tick's fail would refuse it, with the
    verdict copied that long ago and the pull request at ``head``."""
    from scripts.gates import intent, intent_carry, log
    from scripts.gates.base import Call, Who
    from scripts.gates.verdicts import Verdicts
    from scripts.hive import scope

    now = int(time.time() * 1000)
    store: Any = SimpleNamespace(redis=_Marks())
    tick, hive = root / "tick", root / "hive"
    judged = {"url": URL, "head": HEAD}
    own: Any = Verdicts(SLUG, intent.NAME, tick)
    own.write("t1", intent.FAIL, "a probe", now)
    check: Any = intent.Check(SLUG, "coach", now, None, None, Mock(), Mock(), home=tick)
    check._save_pull(TASK, {"verdict": intent.FAIL, "reason": "a probe", "at": now, **judged})
    with (
        patch.object(scope, "readings", return_value="own"),
        patch.object(scope, "all_readings", return_value={AGENT: "own"}),
        patch.object(intent, "pr_head", return_value=head),
        patch.object(intent, "pr_merged", return_value=False),
    ):
        intent_carry.publish(store, SLUG, {"tasks": [TASK]}, now, tick)
        [raw] = [mark.get("intent", "") for mark in store.redis.kept.values()] or [""]
        intent_carry.keep(SLUG, AGENT, "t1", raw, now - seen_ago_ms, hive)
        who, call = Who(name=AGENT, swarm=SLUG, task="t1"), Call("Bash", {"command": f"gh pr merge {URL}"})
        passed = intent.IntentGate().decide(call, who, Verdicts(SLUG, intent.NAME, hive), "coach").allowed
    rows = cast("list[dict[str, Any]]", log.recent(SLUG, home=hive))  # pyright: ignore[reportUnknownMemberType]
    return passed and [row["kind"] for row in rows] == ["observe"]


def reached() -> bool:
    """Whether a fail just copied is recorded on the hive, and neither one no beat renewed for ten minutes nor one of
    another head is."""
    with tempfile.TemporaryDirectory() as root:
        return (
            _recorded(Path(root) / "fresh", 0, HEAD)
            and not _recorded(Path(root) / "old", 10 * MINUTE_MS, HEAD)
            and not _recorded(Path(root) / "moved", 0, "fedcba")
        )
