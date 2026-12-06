from collections.abc import Mapping
from pathlib import Path

import pytest

from hooks.context import quota_policy
from scripts import claude_quota_balancer as balancer
from scripts import codex_router
from scripts.codex_quota import CodexQuota
from scripts.routing import place, reservation
from scripts.routing.settings import FileSettings
from scripts.swarm import store as swarm_store

NOW = 1_000


def _unreachable_store(environ: Mapping[str, str]) -> None:
    raise OSError("isolated routing store")


def _worker_environment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, harness: str, slot: int, masters: int
) -> dict[str, str]:
    store = FileSettings(tmp_path / "routing-settings.json")
    store.set(f"master-account-{harness}", "shared" if slot == 1 else "primary", "operator", NOW)
    if slot != 1:
        store.set(f"master-account-{harness}-{slot}", "shared", "operator", NOW)
    monkeypatch.setattr(place, "_client", lambda environ: None)
    monkeypatch.setattr(swarm_store, "redis_client", _unreachable_store)
    monkeypatch.setattr(
        reservation,
        "interactive_sessions",
        lambda current, account, proc=None: masters if (current, account) == (harness, "shared") else 0,
    )
    monkeypatch.setenv("AGENTIHOOKS_RUNTIME_BACKEND", "local")
    return {
        "AGENTIHOOKS_HOME": str(tmp_path),
        "AGENTIHOOKS_RUNTIME_BACKEND": "local",
        "AGENTIHOOKS_AGENT_NAME": "engineer@1",
        "AH_CC_TOKEN_shared": "claude-fixture",
        "AH_CX_TOKEN_shared": "codex-fixture",
    }


def _select_worker(
    monkeypatch: pytest.MonkeyPatch, harness: str, environ: dict[str, str], week_used: float
) -> tuple[str, int | None]:
    five = balancer.QuotaWindow(10.0, NOW + 60)
    week = balancer.QuotaWindow(week_used, NOW + 600)
    if harness == "claude":
        reading = balancer.ProbeResult("shared", "allowed", "NORMAL", 90.0, five, week)
        monkeypatch.setattr(balancer, "collect_results", lambda *args, **kwargs: ([reading], "live"))
        decision = balancer.select_credential(environ, sessions={}, now=NOW)
        assert decision.credential is not None
        assert decision.max_sessions == balancer.account_cap(reading, NOW)
        return decision.credential.account, decision.max_sessions
    reading = CodexQuota(NOW, "team", five, week)
    account, _, seat = codex_router.select(
        [codex_router.CodexAccount("shared", "AH_CX_TOKEN_shared")],
        {"shared": reading},
        {},
        NOW,
        environ=environ,
    )
    assert seat is not None
    assert seat.cap == codex_router.account_cap(reading, NOW, environ)
    return account.name, seat.cap


@pytest.mark.feature("worker-routes-past-master-reservation")
@pytest.mark.parametrize(
    "harness,slot", [("claude", 1), ("claude", 2), ("claude", 3), ("claude", 4), ("claude", 5), ("codex", 1)]
)
@pytest.mark.parametrize("masters", [1, 2, 3])
def test_workers_route_on_every_master_login_past_all_old_ceilings(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, harness: str, slot: int, masters: int
) -> None:
    environ = _worker_environment(monkeypatch, tmp_path, harness, slot, masters)
    account, cap = _select_worker(monkeypatch, harness, environ, 78.0)
    assert account == "shared"
    assert cap is not None and cap > 0


@pytest.mark.feature("worker-routes-past-master-reservation")
@pytest.mark.parametrize("harness", ["claude", "codex"])
@pytest.mark.parametrize("week_used", [95.0, 95.1])
def test_workers_keep_their_ordinary_week_floor_on_a_master_login(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, harness: str, week_used: float
) -> None:
    environ = _worker_environment(monkeypatch, tmp_path, harness, 1, 1)
    if week_used > 95.0:
        with pytest.raises((balancer.RoutingError, codex_router.RoutingError)):
            _select_worker(monkeypatch, harness, environ, week_used)
    else:
        account, cap = _select_worker(monkeypatch, harness, environ, week_used)
        assert account == "shared"
        assert cap is not None and cap > 0


SLOTS = [("claude", 1), ("claude", 2), ("claude", 3), ("claude", 4), ("claude", 5), ("codex", 1)]
LINES = [(1, 70.0), (2, 60.0), (3, 50.0)]


def _shared_login(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, harness: str, slot: int, masters: int, agent: str
) -> dict[str, str]:
    store = FileSettings(tmp_path / "routing-settings.json")
    store.set(f"master-account-{harness}", "shared" if slot == 1 else "primary", "operator", NOW)
    if slot != 1:
        store.set(f"master-account-{harness}-{slot}", "shared", "operator", NOW)
    monkeypatch.setattr(place, "_client", lambda environ: None)
    monkeypatch.setattr(swarm_store, "redis_client", _unreachable_store)
    monkeypatch.setattr(
        reservation,
        "interactive_sessions",
        lambda current, account, proc=None: masters if (current, account) == (harness, "shared") else 0,
    )
    monkeypatch.setenv("AGENTIHOOKS_RUNTIME_BACKEND", "local")
    return {
        "AGENTIHOOKS_HOME": str(tmp_path),
        "AGENTIHOOKS_RUNTIME_BACKEND": "local",
        "AGENTIHOOKS_AGENT_NAME": agent,
        "AH_CC_TOKEN_shared": "claude-fixture",
        "AH_CX_TOKEN_shared": "codex-fixture",
    }


def _select(monkeypatch: pytest.MonkeyPatch, harness: str, environ: dict[str, str], week_used: float) -> str:
    five = balancer.QuotaWindow(10.0, NOW + 60)
    week = balancer.QuotaWindow(week_used, NOW + 600)
    if harness == "claude":
        reading = balancer.ProbeResult("shared", "allowed", "NORMAL", 90.0, five, week)
        monkeypatch.setattr(balancer, "collect_results", lambda *args, **kwargs: ([reading], "live"))
        decision = balancer.select_credential(environ, sessions={}, now=NOW)
        assert decision.credential is not None
        return decision.credential.account
    account, _, seat = codex_router.select(
        [codex_router.CodexAccount("shared", "AH_CX_TOKEN_shared")],
        {"shared": CodexQuota(NOW, "team", five, week)},
        {},
        NOW,
        environ=environ,
    )
    assert seat is not None
    return account.name


@pytest.mark.feature("worker-refused-on-master-login-past-reservation")
@pytest.mark.parametrize(("harness", "slot"), SLOTS)
@pytest.mark.parametrize(("masters", "line"), LINES)
def test_a_worker_is_refused_on_every_master_login_at_its_reservation_line(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, harness: str, slot: int, masters: int, line: float
) -> None:
    environ = _shared_login(monkeypatch, tmp_path, harness, slot, masters, "engineer@1")
    with pytest.raises((balancer.RoutingError, codex_router.RoutingError)):
        _select(monkeypatch, harness, environ, line)


@pytest.mark.feature("worker-refused-on-master-login-past-reservation")
@pytest.mark.parametrize(("harness", "slot"), SLOTS)
@pytest.mark.parametrize(("masters", "line"), LINES)
def test_a_worker_routes_on_a_master_login_just_below_its_reservation_line(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, harness: str, slot: int, masters: int, line: float
) -> None:
    environ = _shared_login(monkeypatch, tmp_path, harness, slot, masters, "engineer@1")
    assert _select(monkeypatch, harness, environ, line - 0.1) == "shared"


@pytest.mark.feature("worker-refused-on-master-login-past-reservation")
@pytest.mark.parametrize(("harness", "slot"), SLOTS)
@pytest.mark.parametrize(("masters", "line"), LINES)
def test_a_master_still_routes_on_its_login_past_the_reservation_line(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, harness: str, slot: int, masters: int, line: float
) -> None:
    environ = _shared_login(monkeypatch, tmp_path, harness, slot, masters, "master@1")
    assert _select(monkeypatch, harness, environ, line + 8.0) == "shared"


def _hook_decision(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, masters: int, line: float, agent: str
) -> "quota_policy.Decision | None":
    from hooks.context import account_sessions
    from scripts.quick import member
    from scripts.swarm_v2 import quota

    for name, value in _shared_login(monkeypatch, tmp_path, "claude", 1, masters, agent).items():
        monkeypatch.setenv(name, value)
    for name in ("AH_ROUTE_API", "AGENTIHOOKS_TARGET", "AGENTIHOOKS_MASTER_LOGIN_ORDER"):
        monkeypatch.delenv(name, raising=False)
    spare = quota_policy.Candidate("spare", 10.0, 10.0, 0, 0.0, 6)
    monkeypatch.setattr(member, "explicit_authentication", lambda session_id, environ: False)
    monkeypatch.setattr(quota_policy, "_session_windows", lambda session_id: (10.0, line, None, None))
    monkeypatch.setattr(account_sessions, "agent_pid", lambda: 1)
    monkeypatch.setattr(account_sessions, "session_account", lambda pid: "shared")
    monkeypatch.setattr(account_sessions, "sessions_by_account", lambda **kwargs: {})
    monkeypatch.setattr(quota, "fleet_observations", lambda environ: {})
    monkeypatch.setattr(quota_policy, "_other_accounts", lambda sessions, observed: [spare])
    monkeypatch.setattr(quota_policy, "_api_accounts", lambda sessions: [])
    monkeypatch.setattr(quota_policy, "_login_accounts", lambda environ: [])
    monkeypatch.setattr(quota_policy, "push_active", lambda session_id: False)
    return quota_policy.evaluate("s")


@pytest.mark.feature("worker-refused-on-master-login-past-reservation")
@pytest.mark.parametrize(("masters", "line"), LINES)
def test_the_quota_hook_hands_a_worker_off_its_master_login_at_the_reservation_line(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, masters: int, line: float
) -> None:
    decision = _hook_decision(monkeypatch, tmp_path, masters, line, "engineer@1")
    assert decision is not None and decision.target is not None
    assert (decision.action, decision.trigger, decision.target.account) == ("handoff", "week", "spare")
    assert _hook_decision(monkeypatch, tmp_path, masters, line - 0.1, "engineer@1") is None
    assert _hook_decision(monkeypatch, tmp_path, masters, line, "master@1") is None
