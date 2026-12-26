"""Live check that the quota banner follows the week only, asked of the installed banner with made up readings."""

from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch


def told() -> bool:
    """Whether a session hears its week once with its reset and no five hour line, nothing when only the five hours
    change level, and its week again once that changes level."""
    from hooks.context import quota_usage

    def heard(five_used: float, week_used: float) -> list[str]:
        limits: dict[str, Any] = {
            "five_hour": {"used_percentage": five_used, "resets_at": 4_000_000_000},
            "seven_day": {"used_percentage": week_used, "resets_at": 4_000_000_000},
        }
        quota_usage.record_rate_limits("probe", limits, {})
        return (quota_usage.banner_on_change("probe") or "").splitlines()[1:]

    with (
        TemporaryDirectory() as folder,
        patch.object(quota_usage, "AGENTIHOOKS_HOME", Path(folder)),
        patch.object(quota_usage, "_router_reading", return_value=None),
    ):
        first, unchanged, changed = heard(10, 20), heard(99, 20), heard(99, 70)
    return (first, unchanged, changed) == (
        ["7D REMAINING: 80% | resets Tue 07:06 UTC"],
        [],
        ["7D REMAINING: 30% | resets Tue 07:06 UTC"],
    )
