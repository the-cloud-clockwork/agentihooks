"""Live check that the installed weekly count lifts the hold on new features by landings on dev, with no pull request."""

import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock, patch

FLOOR = 300
FEATURE: dict[str, Any] = {"territory": ["scripts/swarm/probe.py"], "claimed_by": ""}


class _Kept(dict[str, str]):
    """The few store calls the weekly report makes, kept in memory."""

    def set(self, key: str, value: str, nx: bool = False, ex: int | None = None) -> bool:
        if nx and key in self:
            return False
        self[key] = value
        return True

    def delete(self, key: str) -> None:
        self.pop(key, None)


def _held(landed: int, repairs: int) -> bool:
    """Whether a feature stays held after a week that ends with that many direct pushes with a new changelog note and
    without one, followed by one landing at the first moment of the next week."""
    from scripts.swarm import change_class, delivery_week

    now = datetime.now(UTC)
    end = delivery_week.week_start(now)
    last = end - timedelta(seconds=1)
    stamps = {f"note{n}": last for n in range(landed)} | {f"repair{n}": last for n in range(repairs)} | {"note": end}
    pushes = [
        {"activity_type": "push", "timestamp": at.isoformat(), "before": "b", "after": name}
        for name, at in stamps.items()
    ]

    def answer(args: list[str], repo_dir: str, run: Callable[..., Any]) -> str:
        if "/activity?" in args[1]:
            asked = "ref=refs/heads/dev&time_period=month&" in args[1]
            return "\n".join(json.dumps(push) for push in pushes if asked)
        if "/compare/" in args[1]:
            added = '"added"' in args[-1] and '"changelog.d/"' in args[-1]
            return "1" if added and "...note" in args[1] else "0"
        return "o/r"

    no_pulls: list[dict[str, Any]] = [{"issueCount": 0, "nodes": []}]
    no_runs: list[dict[str, Any]] = []
    reads = SimpleNamespace(_gh=answer, _search=Mock(return_value=no_pulls), read_runs=Mock(return_value=no_runs))
    kept = _Kept()
    with patch.object(delivery_week, "READS", reads):
        delivery_week.finalize(kept, "o/r", now)
    return change_class.held(FEATURE, delivery_week.recovered(kept))


def lifted() -> bool:
    """Whether one landing above the floor lifts the hold and a repair push above it does not."""
    return not _held(FLOOR + 1, 0) and _held(FLOOR, 1)
