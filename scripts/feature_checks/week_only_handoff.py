"""Live check that a spent five hour window orders no quota handoff and no warning, asked of the installed quota policy
and swarm handoff with made up readings."""

import os
import time
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import patch

ACCOUNT, OTHER = "probe", "other"


def quiet() -> bool:
    """Whether a session and a swarm account at 99% of their five hour window and half their week hear nothing, while a
    spent week still hands off, to an account whose own five hour window is spent."""
    from hooks.context import account_sessions, quota_usage
    from hooks.context import quota_policy as policy
    from scripts import claude_quota_balancer as balancer
    from scripts import operator_env
    from scripts.routing import reservation
    from scripts.swarm import capacity, quota_handoff
    from scripts.swarm_v2 import quota

    other = balancer.ProbeResult(
        OTHER, "allowed", "NORMAL", None, balancer.QuotaWindow(99.0), balancer.QuotaWindow(10.0)
    )

    def decided(five_used: float, week_used: float) -> tuple[str, str] | None:
        limits = {"five_hour": {"used_percentage": five_used}, "seven_day": {"used_percentage": week_used}}
        with (
            patch.dict(os.environ, clear=True),
            patch.object(quota_usage, "_load_native", return_value=limits),
            patch.object(operator_env, "fill"),
            patch.object(balancer, "discover_credentials", return_value=[SimpleNamespace(account=OTHER)]),
            patch.object(balancer, "cached_observations", return_value=[(time.time(), other)]),
            patch.object(policy, "_api_accounts", return_value=[]),
            patch.object(account_sessions, "session_account", return_value=ACCOUNT),
            patch.object(account_sessions, "sessions_by_account", return_value={}),
            patch.object(quota, "fleet_observations", return_value=[]),
            patch.object(reservation, "slot_gate", return_value=reservation.SlotGate("claude", frozenset())),
        ):
            decision = policy.evaluate("")
        return (decision.action, decision.target.account if decision.target else "") if decision else None

    def warned(five_left: float, week_left: float) -> tuple[list[str], bool]:
        account = capacity.Account("claude", ACCOUNT, "OPEN", 0, five_left, week_left, 3)
        swarm = cast(Any, quota_handoff)
        thresholds = swarm.Thresholds.from_env({})
        return swarm.windows(account, thresholds), swarm.exclusion(account, thresholds) != ""

    spent_five = decided(99.0, min(50.0, policy.QUOTA_HANDOFF_WEEK_PCT / 2)), warned(1.0, 50.0)
    spent_week = decided(0.0, 100.0), warned(100.0, 0.0)
    return spent_five == (None, ([], False)) and spent_week == (("handoff", OTHER), (["week"], True))
