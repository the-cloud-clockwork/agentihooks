"""Live check that a spent five hour window orders no quota handoff and no warning, asked of the installed quota policy
and swarm handoff with made up readings."""

import os
from typing import Any, cast
from unittest.mock import patch

ACCOUNT, OTHER = "probe", "other"


def quiet() -> bool:
    """Whether a session and a swarm account at 99% of their five hour window and half their week hear nothing, while a
    spent week still hands off, to an account whose own five hour window is spent."""
    from hooks.context import account_sessions
    from hooks.context import quota_policy as policy
    from scripts.routing import reservation
    from scripts.swarm import capacity, quota_handoff
    from scripts.swarm_v2 import quota

    def decided(five_used: float, week_used: float) -> tuple[str, str] | None:
        with (
            patch.dict(os.environ, clear=True),
            patch.object(policy, "_session_windows", return_value=(five_used, week_used, None, None)),
            patch.object(policy, "_other_accounts", return_value=[policy.Candidate(OTHER, 99.0, 10.0, 0, 0.0)]),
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
