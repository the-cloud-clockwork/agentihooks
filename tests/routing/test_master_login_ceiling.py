from collections.abc import Mapping
from pathlib import Path

import pytest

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
        assert decision.max_sessions == balancer.account_cap(reading, NOW, environ=environ)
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
