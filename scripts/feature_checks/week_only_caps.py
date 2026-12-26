"""Live check that a spent five hour window neither closes nor drains an account, asked of the installed capacity code
with made up readings."""

from typing import Any, cast
from unittest.mock import patch

ACCOUNT = "probe"
NOW_S = 1_000_000.0
RESET_S = 2_000_000


def kept() -> bool:
    """Whether an account at one percent of its five hour window and half its week keeps its worker cap and is not
    drained, while one with a full five hour window and a spent week is closed and drained."""
    from hooks.context import account_sessions
    from scripts import claude_quota_balancer as balancer
    from scripts import session_bands
    from scripts.swarm import capacity, drain_watch
    from scripts.swarm.health.findings import Limits
    from scripts.swarm_v2.kubernetes import approved

    environ = {f"{balancer.TOKEN_PREFIX}{ACCOUNT}": ACCOUNT}

    def read(five_left: float, week_left: float) -> tuple[str, int | None, bool, bool]:
        five, week = balancer.QuotaWindow(100 - five_left, RESET_S), balancer.QuotaWindow(100 - week_left, RESET_S)
        result = balancer.ProbeResult(ACCOUNT, "allowed", "NORMAL", None, five, week)
        with (
            patch.object(balancer, "cached_observations", return_value=[(NOW_S, result)]),
            patch.object(capacity, "_master_snapshot", return_value={}),
            patch.object(account_sessions, "sessions_by_account", return_value={}),
        ):
            [row] = cast(Any, capacity)._claude(environ, NOW_S, refresh=False, worker=True)
        drained = cast(Any, drain_watch).draining(capacity.record(row), Limits(), NOW_S)
        return row.state, row.cap, drained, approved.draining(row.week_left)

    spent_five, spent_week = read(1.0, 50.0), read(100.0, 4.0)
    return spent_five == ("OPEN", session_bands.HIVE_CEILING, False, False) and spent_week == ("CLOSED", 0, True, True)
