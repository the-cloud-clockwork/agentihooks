import json
from pathlib import Path

import pytest

from scripts import claude_quota_balancer as balancer
from scripts import claude_usage, session_bands
from scripts.feature_checks import week_only_ranking
from scripts.swarm import fresh_proof


def _probe(
    account: str, five: float, week: float | None, fable: float | None = None, status: str = "allowed"
) -> balancer.ProbeResult:
    windows = {"five_hour": five, "seven_day": week, "seven_day_overage_included": fable}
    info = {
        "status": status,
        "unifiedWindows": {
            name: {"utilization": used, "resetsAt": 91000} for name, used in windows.items() if used is not None
        },
    }
    event = json.dumps({"type": "rate_limit_event", "rate_limit_info": info})
    return balancer.parse_probe(account, event, 1, include_fable=fable is not None)


def _order(*results: balancer.ProbeResult, include_fable: bool = False) -> list[str]:
    return [result.account for result in balancer.rank_results(list(results), include_fable)]


@pytest.mark.feature("week-only-account-ranking")
def test_a_spent_five_hour_window_ranks_before_an_account_with_less_of_its_week() -> None:
    spent_five, fresh_five = _probe("Z", 0.99, 0.20), _probe("A", 0.0, 0.60)
    assert _order(fresh_five, spent_five) == ["Z", "A"]
    assert (spent_five.margin, spent_five.state) == (80.0, "NORMAL")
    assert spent_five.five_hour.used == 99.0


@pytest.mark.feature("week-only-account-ranking")
def test_equal_weeks_rank_by_name_whatever_their_five_hour_windows_hold() -> None:
    assert _order(_probe("B", 0.0, 0.40), _probe("A", 0.99, 0.40)) == ["A", "B"]


@pytest.mark.feature("week-only-account-ranking")
def test_the_fable_week_still_ranks_when_asked_and_the_five_hour_window_does_not() -> None:
    spent_five, spent_fable = _probe("Z", 0.99, 0.20, 0.30), _probe("A", 0.0, 0.20, 0.50)
    assert _order(spent_fable, spent_five, include_fable=True) == ["Z", "A"]
    assert (spent_five.margin, spent_fable.margin) == (70.0, 50.0)


@pytest.mark.feature("week-only-account-ranking")
def test_no_week_reading_ranks_last_behind_an_account_the_provider_refuses() -> None:
    no_week, refused = _probe("A", 0.0, None), _probe("B", 0.0, 0.10, status="rejected")
    assert _order(no_week, refused, _probe("C", 0.99, 0.90), _probe("D", 0.0, 1.0)) == ["C", "D", "B", "A"]
    assert (refused.state, refused.margin) == ("BLOCKED", 0.0)
    assert (no_week.state, no_week.margin) == ("UNKNOWN", None)


@pytest.mark.feature("week-only-account-ranking")
def test_a_spent_five_hour_window_read_from_the_headers_ranks_on_the_week() -> None:
    prefix = claude_usage.HEADER
    headers = {f"{prefix}status": "allowed", f"{prefix}5h-utilization": "0.99", f"{prefix}7d-utilization": "0.20"}
    found = claude_usage.result("Z", headers, {}, 1)
    assert (found.margin, found.state, found.five_hour.used) == (80.0, "NORMAL", 99.0)


@pytest.mark.feature("week-only-account-ranking")
def test_the_master_overflow_and_a_forced_master_take_the_most_week_left(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    results = [_probe("A", 0.0, 0.60), _probe("Z", 0.99, 0.20)]
    monkeypatch.setattr(balancer, "collect_results", lambda *args, **kwargs: (results, "cached"))
    env = {"AH_CC_TOKEN_A": "a", "AH_CC_TOKEN_Z": "z"}
    full = dict.fromkeys(("A", "Z"), session_bands.OPEN)
    overflow = balancer.select_master_credential(env, cache_file=tmp_path / "c.json", sessions=full, now=1000)
    assert (overflow.account, overflow.source) == ("Z", "master overflow")
    forced = balancer.forced_credential(env, balancer.RoutingError("refused", results), [])
    assert (forced.account, forced.source) == ("Z", "forced master")


@pytest.mark.feature("week-only-account-ranking")
def test_the_registered_check_passes_on_the_installed_order() -> None:
    assert fresh_proof.CHECKS["week-only-account-ranking"] is week_only_ranking.ordered
    assert week_only_ranking.ordered() is True


@pytest.mark.feature("week-only-account-ranking")
def test_the_check_fails_once_the_five_hour_window_orders_accounts(monkeypatch: pytest.MonkeyPatch) -> None:
    def by_five(results: list[balancer.ProbeResult], include_fable: bool = False) -> list[balancer.ProbeResult]:
        return sorted(results, key=lambda result: result.five_hour.used or 0.0)

    monkeypatch.setattr(balancer, "rank_results", by_five)
    assert week_only_ranking.ordered() is False
