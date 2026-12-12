import pytest

from scripts import claude_quota_balancer as balancer
from scripts.swarm import capacity


@pytest.mark.parametrize(
    ("five_used", "expected_cap"),
    [(10, 12), (50, 12), (80, 12), (93, 12), (97, 0)],
)
@pytest.mark.feature("worker-cap-exhaustion")
def test_worker_caps_run_to_the_ceiling_until_the_five_hour_window_is_exhausted(
    monkeypatch: pytest.MonkeyPatch, five_used: int, expected_cap: int
) -> None:
    result = balancer.ProbeResult(
        "a", "allowed", "NORMAL", 100 - five_used, balancer.QuotaWindow(used=five_used), balancer.QuotaWindow(used=0)
    )
    monkeypatch.setattr(balancer, "collect_results", lambda *args, **kwargs: ([], "cached"))
    monkeypatch.setattr(balancer, "cached_observations", lambda **kw: [(100, result)])
    monkeypatch.setattr(capacity.account_sessions, "sessions_by_account", lambda **_: {})
    monkeypatch.setattr(capacity.account_sessions, "codex_sessions_by_account", lambda: {})
    monkeypatch.setattr(capacity.codex_router, "accounts", lambda env: [])
    (row,) = capacity.worker_accounts({"AH_CC_TOKEN_a": "fake"}, 100)
    assert (row.cap, row.five_left, row.week_left) == (expected_cap, 100 - five_used, 100)
    assert row.state == ("CLOSED" if expected_cap == 0 else "DRAIN" if five_used >= 90 else "OPEN")
