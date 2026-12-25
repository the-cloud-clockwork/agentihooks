import pytest

from scripts import claude_quota_balancer as balancer
from scripts import session_bands
from scripts.swarm import capacity, drain_watch, quota_view
from scripts.swarm.health.findings import Limits
from scripts.swarm_v2 import quota
from scripts.swarm_v2.kubernetes import approved
from tests.test_swarm_v2_approved_accounts import NOW_MS, _observe, _route

FIVE_LEFT, WEEK_LEFT = 1.0, 50.0


def _spent_five() -> balancer.ProbeResult:
    return balancer.ProbeResult(
        "a",
        "allowed",
        "NORMAL",
        FIVE_LEFT,
        balancer.QuotaWindow(100 - FIVE_LEFT),
        balancer.QuotaWindow(100 - WEEK_LEFT),
    )


@pytest.mark.feature("week-only-worker-caps")
def test_a_spent_five_hour_window_keeps_the_session_bands_week_cap() -> None:
    assert session_bands.week_cap(WEEK_LEFT) == session_bands.OPEN
    assert session_bands.week_cap(session_bands.WEEK_FLOOR) == session_bands.OPEN
    assert session_bands.week_cap(session_bands.WEEK_FLOOR - 0.1) == 0
    assert not hasattr(session_bands, "HANDOFF_FIVE")


@pytest.mark.feature("week-only-worker-caps")
def test_a_spent_five_hour_window_keeps_the_balancer_cap_and_an_open_launch() -> None:
    result = _spent_five()
    assert balancer.account_cap(result, 1000) == session_bands.OPEN
    assert balancer.account_cap(result, 1000, environ={}) == session_bands.HIVE_CEILING
    assert balancer._launch_refusal(result, 1000, False, set()) == "open"


@pytest.mark.feature("week-only-worker-caps")
def test_a_spent_five_hour_window_keeps_the_swarm_capacity_row_open(monkeypatch: pytest.MonkeyPatch) -> None:
    result = _spent_five()
    monkeypatch.setattr(balancer, "collect_results", lambda *args, **kwargs: ([], "cached"))
    monkeypatch.setattr(balancer, "cached_observations", lambda **kw: [(100, result)])
    monkeypatch.setattr(capacity.account_sessions, "sessions_by_account", lambda **_: {})
    monkeypatch.setattr(capacity.account_sessions, "codex_sessions_by_account", lambda: {})
    monkeypatch.setattr(capacity.codex_router, "accounts", lambda env: [])
    (row,) = capacity.worker_accounts({"AH_CC_TOKEN_a": "fake"}, 100)
    assert (row.state, row.cap, row.five_left, row.week_left) == ("OPEN", 12, FIVE_LEFT, WEEK_LEFT)


@pytest.mark.feature("week-only-worker-caps")
def test_a_spent_five_hour_window_routes_on_the_week_and_does_not_drain() -> None:
    account = {
        "harness": "claude",
        "name": "a",
        "state": "OPEN",
        "sessions": 0,
        "five_left": FIVE_LEFT,
        "week_left": WEEK_LEFT,
        "observed_at": 100.0,
    }
    assert quota_view.routing_left(account) == WEEK_LEFT
    assert not drain_watch.draining(account, Limits(), 100.0)
    assert drain_watch.draining({**account, "week_left": 10.0}, Limits(), 100.0)
    assert drain_watch.draining({**account, "week_left": 10.0, "five_resets_at": 50.0}, Limits(), 100.0)


@pytest.mark.feature("week-only-worker-caps")
def test_a_spent_five_hour_window_keeps_the_swarm_v2_cap_and_kubernetes_approval() -> None:
    store, route = _route({"akey"})
    _observe(store, "akey", five_used=100 - FIVE_LEFT, week_used=100 - WEEK_LEFT)
    reading = route.quota.reading("akey", "claude")
    assert (reading.state, reading.routing_left) == (quota.OBSERVED, WEEK_LEFT)
    assert route.quota.cap("akey", "claude") == session_bands.OPEN
    [row] = approved.FleetAccounts(route, 6)({}, NOW_MS / 1000, refresh=False)
    assert (row.state, row.cap, row.five_left) == ("OPEN", session_bands.OPEN, FIVE_LEFT)
    assert route.choose(2) == "akey"
    _observe(store, "akey", five_used=0.0, week_used=90.0)
    [drained] = approved.FleetAccounts(route, 6)({}, NOW_MS / 1000, refresh=False)
    assert (drained.state, drained.cap) == ("CLOSED", 0)
