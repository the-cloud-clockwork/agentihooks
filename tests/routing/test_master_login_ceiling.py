from collections.abc import Mapping
from pathlib import Path
from unittest.mock import Mock

import pytest

from hooks.context import quota_policy
from scripts import claude_quota_balancer as balancer
from scripts import codex_router
from scripts.codex_quota import CodexQuota
from scripts.events import memory
from scripts.events.config import BusConfig
from scripts.routing import aggregate, master_account, place, reservation
from scripts.routing.master_account import MasterAccount
from scripts.routing.settings import FileSettings, StateSettings
from scripts.routing.slots import INTERACTIVE, SUBSCRIPTION
from scripts.swarm import capacity
from scripts.swarm import store as swarm_store

REASON = reservation.WORKER_REASON
LIVE_MASTER_ACCOUNTS = reservation.live_master_accounts
WORKER = {"AGENTIHOOKS_AGENT_NAME": "engineer@1"}
MASTER = {"AGENTIHOOKS_AGENT_NAME": "master@1"}
FIRST = MasterAccount("claude", "first", "", INTERACTIVE)
THIRD = MasterAccount("claude", "third", "", SUBSCRIPTION, 3)


@pytest.fixture
def environ(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    store = FileSettings(tmp_path / "routing-settings.json")
    store.set("master-account-claude", "first", "operator", 1.0)
    store.set("master-account-claude-3", "third", "operator", 1.0)
    monkeypatch.setattr(place, "_client", lambda env: None)
    monkeypatch.setattr(reservation, "live_master_accounts", lambda harness, env: frozenset({"first", "third"}))
    return {"AGENTIHOOKS_HOME": str(tmp_path), "AH_CC_TOKEN_third": "three"}


def _result(name: str, week_used: float) -> balancer.ProbeResult:
    return balancer.ProbeResult(
        name, "allowed", "NORMAL", 30.0, balancer.QuotaWindow(used=10.0), balancer.QuotaWindow(used=week_used)
    )


def _route(
    environ: dict[str, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, week_used: float, agent: dict[str, str]
) -> str:
    monkeypatch.setattr(balancer, "collect_results", lambda *args, **kwargs: ([_result("third", week_used)], "live"))
    decision = balancer.select_credential({**environ, **agent}, cache_file=tmp_path / "cache.json", sessions={}, now=0)
    assert decision.credential is not None
    return decision.credential.env_name


def _row(name: str, week_left: float) -> capacity.Account:
    return capacity.Account("claude", name, "OPEN", 1, 80.0, week_left, 6)


@pytest.mark.feature("master-login-reservation-every-slot")
def test_the_reader_returns_every_declared_master_login_account(environ: dict[str, str]) -> None:
    assert master_account.load_logins(environ) == (FIRST, THIRD)
    assert master_account.load(environ) == {"claude": FIRST}


@pytest.mark.feature("master-login-reservation-every-slot")
def test_a_worker_offer_on_a_slot_three_account_past_the_ceiling_is_refused(
    environ: dict[str, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(balancer.RoutingError):
        _route(environ, tmp_path, monkeypatch, 30.0, WORKER)
    assert _route(environ, tmp_path, monkeypatch, 30.0, MASTER) == "AH_CC_TOKEN_third"


@pytest.mark.feature("master-login-reservation-every-slot")
def test_a_worker_takes_a_slot_three_account_below_the_ceiling(
    environ: dict[str, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _route(environ, tmp_path, monkeypatch, 29.0, WORKER) == "AH_CC_TOKEN_third"


@pytest.mark.feature("master-login-reservation-every-slot")
def test_capacity_closes_a_slot_three_row_past_the_ceiling_beside_slot_one(environ: dict[str, str]) -> None:
    rows = capacity.reserved_accounts([_row("first", 70.0), _row("third", 70.0), _row("spare", 70.0)], environ)
    assert [(row.name, row.cap, row.reserved) for row in rows] == [
        ("first", 0, REASON),
        ("third", 0, REASON),
        ("spare", 6, ""),
    ]
    rows = capacity.reserved_accounts([_row("first", 71.0), _row("third", 71.0)], environ)
    assert [(row.name, row.cap, row.reserved) for row in rows] == [("first", 6, ""), ("third", 6, "")]


@pytest.mark.feature("master-login-reservation-every-slot")
def test_slot_gate_lists_every_declared_master_login_account_with_a_live_master(environ: dict[str, str]) -> None:
    assert reservation.slot_gate("claude", environ).accounts == frozenset({"first", "third"})
    assert reservation.slot_gate("codex", environ).accounts == frozenset()


@pytest.mark.feature("master-login-reservation-live-master")
def test_slot_gate_closes_only_the_login_with_a_live_master(
    environ: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(reservation, "live_master_accounts", lambda harness, env: frozenset({"first"}))
    gate = reservation.slot_gate("claude", environ)
    assert gate.accounts == frozenset({"first"})
    assert gate.closes("first", 30.0)
    assert not gate.closes("third", 30.0)


@pytest.mark.feature("master-login-reservation-live-master")
def test_slot_gate_closes_nothing_with_no_live_master(environ: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(reservation, "live_master_accounts", lambda harness, env: frozenset())
    gate = reservation.slot_gate("claude", environ)
    assert gate.accounts == frozenset()
    assert not gate.closes("first", 30.0)
    assert not gate.closes("third", 30.0)


@pytest.mark.feature("master-login-reservation-live-master")
def test_slot_gate_reads_hive_master_counts(environ: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(reservation, "live_master_accounts", LIVE_MASTER_ACCOUNTS)
    census = Mock(return_value={"claude:first": {"masters": 1}, "claude:third": {"masters": 0}})
    monkeypatch.setattr(aggregate, "current", census)
    gate = reservation.slot_gate("claude", {**environ, "AGENTIHOOKS_RUNTIME_BACKEND": "kubernetes"})
    assert gate.accounts == frozenset({"first"})
    census.assert_called()


@pytest.mark.feature("master-login-reservation-every-slot")
def test_slot_gate_ignores_the_process_table(environ: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> None:
    census = Mock(side_effect=AssertionError("process census"))
    monkeypatch.setattr(reservation, "interactive_sessions", census)
    assert reservation.slot_gate("claude", environ).accounts == frozenset({"first", "third"})
    census.assert_not_called()


@pytest.mark.feature("master-login-reservation-every-slot")
def test_load_logins_reads_the_store_the_routing_client_opens(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    client = memory.open_bus(BusConfig()).state("routing")
    StateSettings(client).set("master-account-claude-3", "third", "operator", 1.0)
    monkeypatch.setattr(place, "_client", lambda env: client)
    assert master_account.load_logins({"AGENTIHOOKS_HOME": str(tmp_path), "AH_CC_TOKEN_third": "x"}) == (THIRD,)


NOW = 1_000
SLOTS = [("claude", 1), ("claude", 2), ("claude", 3), ("claude", 4), ("claude", 5), ("codex", 1)]
LINES = [(0, 30.0), (1, 30.0), (3, 30.0)]


def _unreachable_store(environ: Mapping[str, str]) -> None:
    raise OSError("isolated routing store")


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
        "live_master_accounts",
        lambda current, environ: frozenset({"shared"}) if current == harness and masters > 0 else frozenset(),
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
def test_a_worker_is_refused_on_every_live_master_login_at_its_reservation_line(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, harness: str, slot: int, masters: int, line: float
) -> None:
    environ = _shared_login(monkeypatch, tmp_path, harness, slot, masters, "engineer@1")
    if masters > 0:
        with pytest.raises((balancer.RoutingError, codex_router.RoutingError)):
            _select(monkeypatch, harness, environ, line)
    else:
        assert _select(monkeypatch, harness, environ, line) == "shared"


@pytest.mark.feature("worker-refused-on-master-login-past-reservation")
@pytest.mark.parametrize(("harness", "slot"), SLOTS)
@pytest.mark.parametrize(("masters", "line"), LINES)
def test_a_worker_routes_on_a_master_login_just_below_its_reservation_line(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, harness: str, slot: int, masters: int, line: float
) -> None:
    environ = _shared_login(monkeypatch, tmp_path, harness, slot, masters, "engineer@1")
    assert _select(monkeypatch, harness, environ, line - 1.0) == "shared"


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
def test_the_quota_hook_hands_a_worker_off_its_live_master_login_at_the_reservation_line(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, masters: int, line: float
) -> None:
    decision = _hook_decision(monkeypatch, tmp_path, masters, line, "engineer@1")
    if masters > 0:
        assert decision is not None and decision.target is not None
        assert (decision.action, decision.trigger, decision.target.account) == ("handoff", "week", "spare")
    else:
        assert decision is None
    assert _hook_decision(monkeypatch, tmp_path, masters, line - 0.1, "engineer@1") is None
    assert _hook_decision(monkeypatch, tmp_path, masters, line, "master@1") is None
