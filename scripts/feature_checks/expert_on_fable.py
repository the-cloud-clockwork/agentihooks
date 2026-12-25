"""Live check that the installed launcher starts an expert on Fable or refuses it by name, never on another model."""

import contextlib
import io
from typing import Any
from unittest.mock import patch

PROMPT = ["--", "the mission"]
ASKED = ["--model", "fable", *PROMPT]


def held() -> bool:
    """Whether an expert's unread account is read again and keeps Fable, an expert with no account left is refused by
    name, and another lane's replacement model stays ahead of the prompt with its swap told."""
    from scripts import claude_quota_balancer as quota
    from scripts.routing import model_route
    from scripts.swarm import default_models, effort_range, expert_launch

    decision = quota.RouteDecision(quota.Credential("AH_CC_TOKEN_probe", "probe"), None, "forced")
    unread = (False, f"{quota.UNREAD} unknown; reset unknown")
    environ = {effort_range.LANE_ENV: expert_launch.LANE}

    def account(readings: list[tuple[bool, str]]) -> tuple[Any, int]:
        with (
            patch.object(quota, "model_eligibility", side_effect=readings),
            patch.object(quota, "collect_results", return_value=([], "live")) as reads,
            patch.object(quota, "select_credential", side_effect=quota.RoutingError("no other account")),
            patch("hooks.context.account_sessions.sessions_by_account", return_value={}),
        ):
            try:
                return model_route.fable_account(decision, environ, claude_bin="claude"), reads.call_count
            except quota.RoutingError as refused:
                return str(refused), reads.call_count

    kept = account([unread, (True, "")]) == (decision, 1)
    refused, _ = account([unread, (False, "Fable week exhausted")])
    named = str(refused).startswith(f"{expert_launch.NO_FABLE}: probe: Fable week exhausted")
    with (
        patch.object(quota, "model_eligibility", return_value=unread),
        contextlib.redirect_stderr(io.StringIO()),
    ):
        args, told = model_route.settled(ASKED, "probe", {})
    fallback = default_models.DEFAULTS[expert_launch.HARNESS]
    return kept and named and args == ["--model", fallback, *PROMPT] and model_route.SWAP in told
