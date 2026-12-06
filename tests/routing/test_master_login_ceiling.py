from collections.abc import Mapping
from pathlib import Path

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

REASON = "reserved for 1 live master: workers stop at 70% of the week"
WORKER = {"AGENTIHOOKS_AGENT_NAME": "engineer@1"}
MASTER = {"AGENTIHOOKS_AGENT_NAME": "master@1"}
FIRST = MasterAccount("claude", "first", "", INTERACTIVE)
THIRD = MasterAccount("claude", "third", "", SUBSCRIPTION, 3)
SESSIONS = reservation.interactive_sessions


@pytest.fixture
def environ(tmp_path, monkeypatch):
    store = FileSettings(tmp_path / "routing-settings.json")
    store.set("master-account-claude", "first", "operator", 1.0)
    store.set("master-account-claude-3", "third", "operator", 1.0)
    monkeypatch.setattr(place, "_client", lambda environ: None)
    monkeypatch.setattr(reservation, "_store", lambda environ: None)
    monkeypatch.setattr(reservation, "interactive_sessions", lambda harness, slug, proc=None: 0)
    monkeypatch.setattr(reservation, "master_agents", lambda store, harness, slug: int(harness == "claude"))
    return {"AGENTIHOOKS_HOME": str(tmp_path), "AH_CC_TOKEN_third": "three"}


def _result(name, week_used):
    return balancer.ProbeResult(
        name, "allowed", "NORMAL", 30.0, balancer.QuotaWindow(used=10.0), balancer.QuotaWindow(used=week_used)
    )


def _route(environ, tmp_path, monkeypatch, week_used, agent):
    monkeypatch.setattr(balancer, "collect_results", lambda *a, **k: ([_result("third", week_used)], "live"))
    decision = balancer.select_credential({**environ, **agent}, cache_file=tmp_path / "cache.json", sessions={}, now=0)
    assert decision.credential is not None
    return decision.credential.env_name


def _row(name, week_left):
    return capacity.Account("claude", name, "OPEN", 1, 80.0, week_left, 6)


@pytest.mark.feature("master-login-reservation-every-slot")
def test_the_reader_returns_every_declared_master_login_account(environ):
    assert master_account.load_logins(environ) == (FIRST, THIRD)
    assert master_account.load(environ) == {"claude": FIRST}


@pytest.mark.feature("master-login-reservation-every-slot")
def test_a_worker_offer_on_a_slot_three_account_past_the_ceiling_is_refused(environ, tmp_path, monkeypatch):
    with pytest.raises(balancer.RoutingError):
        _route(environ, tmp_path, monkeypatch, 70.0, WORKER)
    assert _route(environ, tmp_path, monkeypatch, 70.0, MASTER) == "AH_CC_TOKEN_third"


@pytest.mark.feature("master-login-reservation-every-slot")
def test_a_worker_takes_a_slot_three_account_below_the_ceiling(environ, tmp_path, monkeypatch):
    assert _route(environ, tmp_path, monkeypatch, 69.9, WORKER) == "AH_CC_TOKEN_third"


@pytest.mark.feature("master-login-reservation-every-slot")
def test_capacity_closes_a_slot_three_row_past_the_ceiling_beside_slot_one(environ):
    rows = capacity.reserved_accounts([_row("first", 30.0), _row("third", 30.0), _row("spare", 30.0)], environ)
    assert [(row.name, row.cap, row.reserved) for row in rows] == [
        ("first", 0, REASON),
        ("third", 0, REASON),
        ("spare", 6, ""),
    ]
    rows = capacity.reserved_accounts([_row("first", 30.1), _row("third", 30.1)], environ)
    assert [(row.name, row.cap, row.reserved) for row in rows] == [("first", 6, ""), ("third", 6, "")]


@pytest.mark.feature("master-login-reservation-every-slot")
def test_slot_one_readers_keep_the_single_declared_account(environ):
    assert reservation.current("claude", environ) == reservation.Reservation("claude", "first", 1)
    assert reservation.for_worker("claude", {**environ, **WORKER}) == reservation.Reservation("claude", "first", 1)
    assert reservation.current("codex", environ) is None


@pytest.mark.feature("master-login-reservation-every-slot")
def test_other_logins_leave_out_slot_one_and_master_sessions(environ):
    third = reservation.Reservation("claude", "third", 1)
    assert reservation.other_logins_for_worker("claude", {**environ, **WORKER}) == (third,)
    assert reservation.other_logins_for_worker("claude", {**environ, **MASTER}) == ()
    assert reservation.other_logins("codex", environ) == ()


@pytest.mark.feature("master-login-reservation-every-slot")
def test_other_logins_count_the_hive_masters_on_each_login(environ, monkeypatch):
    monkeypatch.setenv("AGENTIHOOKS_RUNTIME_BACKEND", "local")
    monkeypatch.setattr(aggregate, "current", lambda now: {aggregate.name("claude:third"): {"masters": 1}})
    held = reservation.other_logins("claude", {**environ, "AGENTIHOOKS_RUNTIME_BACKEND": "kubernetes"})
    assert held == (reservation.Reservation("claude", "third", 2),)


@pytest.mark.feature("master-login-reservation-every-slot")
def test_other_logins_count_interactive_masters_in_the_given_process_table(environ, tmp_path, monkeypatch):
    monkeypatch.setattr(reservation, "interactive_sessions", SESSIONS)
    monkeypatch.setattr(reservation, "master_agents", lambda store, harness, slug: 0)
    proc = tmp_path / "proc" / "10"
    proc.mkdir(parents=True)
    (proc / "cmdline").write_bytes(b"claude\0")
    (proc / "comm").write_text("claude\n")
    (proc / "stat").write_text("10 (claude) S 1 1 1 0 -1\n")
    (proc / "environ").write_bytes(b"AH_ROUTE_INTERACTIVE_third=1\0")
    held = reservation.other_logins("claude", environ, tmp_path / "proc")
    assert held == (reservation.Reservation("claude", "third", 1),)


@pytest.mark.feature("master-login-reservation-every-slot")
def test_load_logins_reads_the_store_the_routing_client_opens(tmp_path, monkeypatch):
    client = memory.open_bus(BusConfig()).state("routing")
    StateSettings(client).set("master-account-claude-3", "third", "operator", 1.0)
    monkeypatch.setattr(place, "_client", lambda environ: client)
    assert master_account.load_logins({"AGENTIHOOKS_HOME": str(tmp_path), "AH_CC_TOKEN_third": "x"}) == (THIRD,)


NOW = 1_000
SLOTS = [("claude", 1), ("claude", 2), ("claude", 3), ("claude", 4), ("claude", 5), ("codex", 1)]
LINES = [(1, 70.0), (2, 60.0), (3, 50.0)]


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
