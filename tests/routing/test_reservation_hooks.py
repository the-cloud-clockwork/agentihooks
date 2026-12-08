from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from scripts import claude_quota_balancer as balancer
from scripts import codex_router
from scripts.codex_quota import CodexQuota
from scripts.routing import reservation
from scripts.routing.master_account import MasterAccount
from scripts.swarm import capacity, quota_view

ONE = reservation.SlotGate("claude", frozenset({"main"}))
REASON = reservation.WORKER_REASON


def _row(name: str = "main", week_left: float | None = 70.0, harness: str = "claude", **extra: Any) -> capacity.Account:
    return capacity.Account(harness, name, "OPEN", 1, 80.0, week_left, 6, **extra)


def _held_for(harness: str, slug: str) -> Callable[[str, Mapping[str, str]], reservation.Reservation | None]:
    return lambda asked, environ: reservation.Reservation(harness, slug, 1) if asked == harness else None


def _gate_for(harness: str, slug: str) -> Callable[[str, Mapping[str, str]], reservation.SlotGate]:
    return lambda asked, environ: reservation.SlotGate(asked, frozenset({slug}) if asked == harness else frozenset())


@pytest.mark.feature("worker-refused-on-master-login-past-reservation")
def test_capacity_accounts_reserve_the_declared_account_per_harness(monkeypatch: pytest.MonkeyPatch) -> None:
    claude, codex = _row(), _row(harness="codex")
    monkeypatch.setattr(capacity, "_claude", lambda environ, now, refresh=True: [claude])
    monkeypatch.setattr(capacity, "_codex", lambda environ, now, refresh: [codex])
    monkeypatch.setattr(reservation, "slot_gate", _gate_for("claude", "main"))
    rows = capacity.accounts({}, 0.0, refresh=False)
    assert [(row.harness, row.cap, row.reserved) for row in rows] == [("claude", 0, REASON), ("codex", 6, "")]


def test_row_marks_carry_the_reservation_reason(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.routing import master_account

    declared = MasterAccount("claude", "main")
    monkeypatch.setattr(master_account, "load", lambda environ: {"claude": declared})
    monkeypatch.setattr(reservation, "current", _held_for("claude", "main"))
    assert master_account.row_marks("now", {}) == balancer.RowMarks("now", declared, REASON)
    monkeypatch.setattr(reservation, "current", lambda harness, environ: None)
    assert master_account.row_marks("now", {}) == balancer.RowMarks("now", declared, "")


def test_capacity_closes_the_master_account_for_workers() -> None:
    rows = capacity.reserve([_row(), _row(week_left=71.0), _row("other"), _row(harness="codex")], ONE)
    assert [(row.cap, row.state, row.reserved) for row in rows] == [
        (0, "CLOSED", REASON),
        (6, "OPEN", ""),
        (6, "OPEN", ""),
        (6, "OPEN", ""),
    ]
    assert capacity.reserve([_row(week_left=None)], ONE)[0].cap == 6
    assert capacity.reserve([_row(kind="api")], ONE)[0].cap == 6
    assert capacity.reserve([_row()], None)[0].cap == 6


def test_record_keeps_rows_without_a_reservation_unchanged() -> None:
    assert "reserved" not in capacity.record(_row())
    assert capacity.record(_row(reserved=REASON))["reserved"] == REASON
    assert capacity.record(_row(kind="api", reserved=REASON))["reserved"] == REASON
    assert "reserved" not in capacity.record(_row(kind="api"))


def test_quota_view_names_the_reservation() -> None:
    row = capacity.record(capacity.reserve([_row()], ONE)[0])
    line = quota_view._account_line(row, [row], 0)
    assert line.endswith(f"routing 70% left, {REASON}  sessions 1")
    assert ", reserved" not in quota_view._account_line(capacity.record(_row()), [row], 0)


def _result(name: str, week_used: float) -> balancer.ProbeResult:
    return balancer.ProbeResult(
        name, "allowed", "NORMAL", 30.0, balancer.QuotaWindow(used=10.0), balancer.QuotaWindow(used=week_used)
    )


@pytest.mark.feature("worker-refused-on-master-login-past-reservation")
def test_claude_token_source_caps_workers_on_the_master_account() -> None:
    source = balancer.ClaudeTokenSource(gate=ONE)
    open_cap = balancer.ClaudeTokenSource().cap(_result("main", 30.0), 0.0)
    assert open_cap is not None and open_cap > 0
    assert source.cap(_result("main", 30.0), 0.0) == 0
    assert source.cap(_result("main", 29.0), 0.0) == open_cap
    assert source.cap(_result("other", 90.0), 0.0) == open_cap


@pytest.mark.feature("worker-refused-on-master-login-past-reservation")
def test_codex_source_caps_workers_on_the_master_account() -> None:
    held = reservation.SlotGate("codex", frozenset({"default"}))
    source = codex_router.CodexAccountSource(gate=held)
    week = balancer.QuotaWindow(used=30.0)
    reading = CodexQuota(0.0, "pro", balancer.QuotaWindow(used=10.0), week)
    assert source._cap("default", reading, 0.0) == 0
    assert source._cap("spare", reading, 0.0) == codex_router.account_cap(reading, 0.0)
    assert source._cap("default", None, 0.0) is None
    assert codex_router.CodexAccountSource()._cap("default", reading, 0.0) == codex_router.account_cap(reading, 0.0)


def test_balance_table_names_the_reservation() -> None:
    master = MasterAccount("claude", "main")
    marks = balancer.RowMarks("", master, REASON)
    table = balancer.render_table([_result("main", 75.0)], now=0, marks=marks)
    assert table.splitlines()[-2:] == ["", f"main: {REASON}"]
    assert REASON not in balancer.render_table([_result("main", 75.0)], now=0, marks=balancer.RowMarks("", master))
    assert REASON not in balancer.render_table(
        [_result("main", 75.0)], now=0, marks=balancer.RowMarks("", None, REASON)
    )


MASTER_ENV = {"AGENTIHOOKS_AGENT_NAME": "master@1"}
WORKER_ENV = {"AGENTIHOOKS_AGENT_NAME": "engineer@1"}


@pytest.mark.feature("worker-refused-on-master-login-past-reservation")
def test_claude_routing_skips_the_master_account_for_workers_only(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(reservation, "slot_gate", _gate_for("claude", "MAIN"))
    monkeypatch.setattr(
        balancer, "collect_results", lambda *a, **k: ([_result("MAIN", 75.0), _result("SPARE", 30.0)], "live")
    )
    tokens = {"AH_CC_TOKEN_MAIN": "main-secret", "AH_CC_TOKEN_SPARE": "spare-secret"}

    def chosen(environ: dict[str, str], sessions: dict[str, int]) -> str:
        decision = balancer.select_credential(
            {**tokens, **environ}, cache_file=tmp_path / "cache.json", sessions=sessions, now=0
        )
        assert decision.credential is not None
        return decision.credential.env_name

    assert chosen(WORKER_ENV, {"MAIN": 0}) == "AH_CC_TOKEN_SPARE"
    assert chosen(MASTER_ENV, {"SPARE": 6}) == "AH_CC_TOKEN_MAIN"


@pytest.mark.feature("worker-refused-on-master-login-past-reservation")
def test_codex_routing_skips_the_master_account_for_workers_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(reservation, "slot_gate", _gate_for("codex", "default"))
    quotas = {"default": CodexQuota(0.0, "team", balancer.QuotaWindow(20.0), balancer.QuotaWindow(80.0))}
    pool = [codex_router.CodexAccount("default")]
    account, _, _ = codex_router.select(pool, quotas, {}, 0.0, environ=MASTER_ENV)
    assert account.name == "default"
    with pytest.raises(codex_router.RoutingError):
        codex_router.select(pool, quotas, {}, 0.0, environ=WORKER_ENV)


@pytest.mark.feature("worker-master-slot-gate")
@pytest.mark.parametrize("harness", ["claude", "codex"])
def test_worker_sources_reopen_a_slot_after_its_week_resets(harness: str) -> None:
    gate = reservation.SlotGate(harness, frozenset({"main"}))
    five = balancer.QuotaWindow(10.0, 1000)
    week = balancer.QuotaWindow(90.0, 100)
    if harness == "claude":
        source = balancer.ClaudeTokenSource(gate=gate)
        reading = balancer.ProbeResult("main", "allowed", "NORMAL", 10.0, five, week)
        assert source.cap(reading, 99.0) == 0
        assert (source.cap(reading, 101.0) or 0) > 0
    else:
        source = codex_router.CodexAccountSource(gate=gate)
        reading = CodexQuota(99.0, "team", five, week)
        assert source._cap("main", reading, 99.0) == 0
        assert (source._cap("main", reading, 101.0) or 0) > 0


@pytest.mark.feature("worker-master-slot-gate")
@pytest.mark.parametrize(
    ("used", "resets_at", "now", "refused"),
    [(29.0, None, 0.0, False), (30.0, None, 0.0, True), (90.0, 100, 99.0, True), (90.0, 100, 101.0, False)],
)
def test_forced_codex_worker_routes_obey_the_slot_gate(
    monkeypatch: pytest.MonkeyPatch, used: float, resets_at: int | None, now: float, refused: bool
) -> None:
    monkeypatch.setattr(reservation, "slot_gate", _gate_for("codex", "shared"))
    pool = [codex_router.CodexAccount("shared")]
    quotas = {"shared": CodexQuota(0.0, "team", balancer.QuotaWindow(10.0), balancer.QuotaWindow(used, resets_at))}
    if refused:
        with pytest.raises(codex_router.RoutingError, match="reserved master slot"):
            codex_router.select(pool, quotas, {}, now, route="shared", environ=WORKER_ENV)
    else:
        assert codex_router.select(pool, quotas, {}, now, route="shared", environ=WORKER_ENV)[0].name == "shared"
    assert codex_router.select(pool, quotas, {}, now, route="shared", environ=MASTER_ENV)[0].name == "shared"


@pytest.mark.feature("worker-master-slot-gate")
@pytest.mark.parametrize("route", ["shared", "named:shared", "named:AH_CC_TOKEN_shared"])
@pytest.mark.parametrize(("used", "refused"), [(29.0, False), (30.0, True)])
def test_forced_claude_worker_routes_obey_the_slot_gate(
    monkeypatch: pytest.MonkeyPatch, route: str, used: float, refused: bool
) -> None:
    monkeypatch.setattr(reservation, "slot_gate", _gate_for("claude", "shared"))
    collect = Mock(return_value=([_result("shared", used)], "cached"))
    monkeypatch.setattr(balancer, "collect_results", collect)
    environ = {**WORKER_ENV, "AH_CC_TOKEN_shared": "fixture", "AH_CC_TOKEN_other": "other-fixture"}

    def chosen(active_env: dict[str, str], selected_route: str) -> str:
        decision = balancer.forced(active_env, selected_route)
        assert decision.credential is not None
        return decision.credential.account

    if refused:
        with pytest.raises(balancer.RoutingError, match="reserved master slot"):
            chosen(environ, route)
    else:
        assert chosen(environ, route) == "shared"
    collect.assert_called_once_with([balancer.Credential("AH_CC_TOKEN_shared", "fixture")], environ=environ)
    collect.reset_mock()
    assert chosen({**environ, **MASTER_ENV}, route) == "shared"
    assert chosen(environ, "other") == "other"
    collect.assert_not_called()


@pytest.mark.feature("worker-master-slot-gate")
def test_forced_claude_worker_route_reopens_after_the_week_resets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(reservation, "slot_gate", _gate_for("claude", "shared"))
    reading = balancer.ProbeResult(
        "shared", "allowed", "NORMAL", 10.0, balancer.QuotaWindow(10.0, 1000), balancer.QuotaWindow(90.0, 100)
    )
    monkeypatch.setattr(balancer, "collect_results", lambda *args, **kwargs: ([reading], "cached"))
    environ = {**WORKER_ENV, "AH_CC_TOKEN_shared": "fixture"}
    monkeypatch.setattr(balancer.time, "time", lambda: 99.0)
    with pytest.raises(balancer.RoutingError, match="reserved master slot") as refused:
        balancer.forced(environ, "shared")
    assert refused.value.results == [reading]
    monkeypatch.setattr(balancer.time, "time", lambda: 101.0)
    decision = balancer.forced(environ, "shared")
    assert decision.credential is not None
    assert decision.credential.account == "shared"
    assert decision.source == "forced"


@pytest.mark.feature("worker-slot-gate-fail-closed")
@pytest.mark.parametrize("route", ["shared", "named:shared", "named:AH_CC_TOKEN_shared"])
@pytest.mark.parametrize("empty_results", [False, True])
def test_forced_claude_worker_refuses_a_missing_week_reading(
    monkeypatch: pytest.MonkeyPatch, route: str, empty_results: bool
) -> None:
    monkeypatch.setattr(reservation, "slot_gate", _gate_for("claude", "shared"))
    result = balancer.ProbeResult(
        "shared", "allowed", "NORMAL", 30.0, balancer.QuotaWindow(10.0), balancer.QuotaWindow()
    )
    results = [] if empty_results else [result]
    collect = Mock(return_value=(results, "cached"))
    monkeypatch.setattr(balancer, "collect_results", collect)
    environ = {**WORKER_ENV, "AH_CC_TOKEN_shared": "fixture"}
    with pytest.raises(balancer.RoutingError, match="reserved master slot") as refused:
        balancer.forced(environ, route)
    assert refused.value.results == results
    collect.assert_called_once_with([balancer.Credential("AH_CC_TOKEN_shared", "fixture")], environ=environ)
    collect.reset_mock()
    assert balancer.forced({**environ, **MASTER_ENV}, route).credential == balancer.Credential(
        "AH_CC_TOKEN_shared", "fixture"
    )
    collect.assert_not_called()


@pytest.mark.feature("worker-slot-gate-fail-closed")
@pytest.mark.parametrize("absent_quota", [False, True])
def test_forced_codex_worker_refuses_a_missing_week_reading(
    monkeypatch: pytest.MonkeyPatch, absent_quota: bool
) -> None:
    monkeypatch.setattr(reservation, "slot_gate", _gate_for("codex", "shared"))
    reading = CodexQuota(0.0, "team", balancer.QuotaWindow(10.0), balancer.QuotaWindow())
    quotas = {} if absent_quota else {"shared": reading}
    pool = [codex_router.CodexAccount("shared")]
    with pytest.raises(codex_router.RoutingError, match="reserved master slot"):
        codex_router.select(pool, quotas, {}, 0.0, route="shared", environ=WORKER_ENV)
    assert codex_router.select(pool, quotas, {}, 0.0, route="shared", environ=MASTER_ENV)[0].name == "shared"


@pytest.mark.feature("worker-slot-gate-fail-closed")
@pytest.mark.parametrize("route", ["", "shared", "named:shared", "named:AH_CC_TOKEN_shared"])
def test_claude_worker_refuses_an_unreadable_master_login_list(monkeypatch: pytest.MonkeyPatch, route: str) -> None:
    monkeypatch.setattr(reservation.master_account, "load_logins", Mock(side_effect=OSError("unreachable")))
    collect = Mock(return_value=([_result("shared", 10.0)], "cached"))
    monkeypatch.setattr(balancer, "collect_results", collect)
    monkeypatch.setattr(balancer, "_api_side", Mock(return_value=([], 0)))
    monkeypatch.setattr(balancer, "_closed", Mock(return_value=[]))
    environ = {**WORKER_ENV, "AH_CC_TOKEN_shared": "fixture"}

    def choose(active_env: dict[str, str]) -> balancer.RouteDecision:
        if route:
            return balancer.forced(active_env, route)
        return balancer.select_credential(active_env, sessions={}, now=0.0)

    with pytest.raises(balancer.RoutingError, match="master login list unavailable"):
        choose(environ)
    assert choose({**environ, **MASTER_ENV}).credential == balancer.Credential("AH_CC_TOKEN_shared", "fixture")


@pytest.mark.feature("worker-slot-gate-fail-closed")
@pytest.mark.parametrize("route", ["", "shared"])
def test_codex_worker_refuses_an_unreadable_master_login_list(monkeypatch: pytest.MonkeyPatch, route: str) -> None:
    monkeypatch.setattr(reservation.master_account, "load_logins", Mock(side_effect=OSError("unreachable")))
    monkeypatch.setattr(codex_router.place, "api_side", Mock(return_value=([], 0)))
    monkeypatch.setattr(codex_router.place, "closure", Mock(return_value=[]))
    reading = CodexQuota(0.0, "team", balancer.QuotaWindow(10.0), balancer.QuotaWindow(10.0))
    pool = [codex_router.CodexAccount("shared")]
    with pytest.raises(codex_router.RoutingError, match="master login list unavailable"):
        codex_router.select(pool, {"shared": reading}, {}, 0.0, route=route, environ=WORKER_ENV)
    assert codex_router.select(pool, {"shared": reading}, {}, 0.0, route=route, environ=MASTER_ENV)[0].name == "shared"
