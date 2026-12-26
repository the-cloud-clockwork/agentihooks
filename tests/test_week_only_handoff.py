import json
import time
from dataclasses import asdict, fields
from pathlib import Path

import pytest

from hooks.context import quota_policy as qp
from scripts.feature_checks import week_only_handoff
from scripts.inbox.store import InboxStore
from scripts.swarm import capacity, fresh_proof, quota_handoff, quota_notice
from scripts.swarm.store import AgentRecord, RedisStore


def _evaluate(monkeypatch: pytest.MonkeyPatch, five_used: float, week_used: float) -> list[dict]:
    from hooks.context import account_sessions, quota_usage
    from scripts.routing import reservation
    from scripts.swarm_v2 import quota

    for name in ("AH_ROUTE_API", "AGENTIHOOKS_TARGET", "AGENTIHOOKS_AGENT_NAME"):
        monkeypatch.delenv(name, raising=False)
    five = {"used_percentage": five_used, "resets_at": time.time() + 600}
    limits = {"five_hour": five, "seven_day": {"used_percentage": week_used}}
    monkeypatch.setattr(quota_usage, "_load_native", lambda session_id: limits)
    monkeypatch.setattr(account_sessions, "agent_pid", lambda: 1)
    monkeypatch.setattr(account_sessions, "session_account", lambda pid: "main")
    monkeypatch.setattr(account_sessions, "sessions_by_account", lambda **_: {})
    monkeypatch.setattr(quota, "fleet_observations", lambda environ: {})
    monkeypatch.setattr(qp, "_other_accounts", lambda sessions, observed: [])
    monkeypatch.setattr(qp, "_api_accounts", lambda sessions: [])
    monkeypatch.setattr(qp, "push_active", lambda session_id: False)
    monkeypatch.setattr(reservation, "slot_gate", lambda harness, environ: reservation.SlotGate("claude", frozenset()))
    decided: list[dict] = []
    monkeypatch.setattr(qp, "decide_reserved", lambda ceiling, **inputs: decided.append(inputs))
    qp.evaluate("s")
    return decided


def _account(five_left: float | None, week_left: float | None) -> capacity.Account:
    return capacity.Account("claude", "a", "OPEN", 0, five_left, week_left, 3)


@pytest.mark.feature("week-only-quota-handoff")
def test_a_spent_five_hour_window_with_half_the_week_gets_no_decision(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _evaluate(monkeypatch, 99.0, 50.0) == []


@pytest.mark.feature("week-only-quota-handoff")
def test_the_week_line_still_reaches_the_decision(monkeypatch: pytest.MonkeyPatch) -> None:
    [inputs] = _evaluate(monkeypatch, 10.0, qp.QUOTA_HANDOFF_WEEK_PCT)
    assert inputs["week_used"] == qp.QUOTA_HANDOFF_WEEK_PCT
    assert "five_used" not in inputs and "five_reset" not in inputs


@pytest.mark.feature("week-only-quota-handoff")
def test_decide_reads_the_week_only() -> None:
    other = qp.Candidate("b", 10.0, 0, time.time(), 6)
    assert qp.decide(account="a", week_used=97.9, week_reset=None, others=[other], push=False) is None
    decision = qp.decide(account="a", week_used=98.0, week_reset=None, others=[other], push=False)
    assert decision is not None
    assert (decision.action, decision.trigger, decision.target) == ("handoff", "week", other)
    assert other.routing_left == 90.0


@pytest.mark.feature("week-only-quota-handoff")
@pytest.mark.parametrize("five", [{"used": 100.0, "resets_at": 4_000_000_000}, {"used": 10.0}, None, "absent"])
@pytest.mark.parametrize(("week_used", "action"), [(97.0, None), (98.5, "handoff")])
def test_an_older_router_cache_with_any_five_hour_window_gives_the_same_answer(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    five: dict[str, float] | str | None,
    week_used: float,
    action: str | None,
) -> None:
    from hooks.context import account_sessions, quota_usage
    from scripts.routing import reservation

    for name in ("AH_ROUTE_API", "AGENTIHOOKS_TARGET", "AGENTIHOOKS_AGENT_NAME", "AGENTIHOOKS_FLEET_QUOTA"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    monkeypatch.setenv("AH_CC_TOKEN_beta", "available")
    stored = {
        "account": "beta",
        "provider_status": "allowed",
        "seven_day": {"used": 30.0, "resets_at": 4_000_000_000},
        **({} if five == "absent" else {"five_hour": five}),
    }
    accounts = {"AH_CC_TOKEN_beta": {"observed_at": time.time(), "result": stored}}
    cache = {"version": 1, "modes": {"normal": {"accounts": accounts}}}
    (tmp_path / "claude-router-cache.json").write_text(json.dumps(cache), encoding="utf-8")
    limits = {"five_hour": {"used_percentage": 100.0}, "seven_day": {"used_percentage": week_used}}
    monkeypatch.setattr(quota_usage, "_load_native", lambda session_id: limits)
    monkeypatch.setattr(account_sessions, "agent_pid", lambda: 1)
    monkeypatch.setattr(account_sessions, "session_account", lambda pid: "main")
    monkeypatch.setattr(account_sessions, "sessions_by_account", lambda **_: {})
    monkeypatch.setattr(reservation, "slot_gate", lambda harness, environ: reservation.SlotGate("claude", frozenset()))
    monkeypatch.setattr(qp, "_api_accounts", lambda sessions: [])
    decision = qp.evaluate("s")
    assert (decision.action if decision else None) == action
    if decision:
        assert decision.target is not None
        assert (decision.target.account, decision.target.week_used, decision.week_used) == ("beta", 30.0, week_used)


@pytest.mark.feature("week-only-quota-handoff")
def test_the_policy_carries_no_five_hour_figure(monkeypatch: pytest.MonkeyPatch) -> None:
    from hooks.context import quota_usage

    monkeypatch.delenv("AGENTIHOOKS_TARGET", raising=False)
    limits = {
        "five_hour": {"used_percentage": 40.0, "resets_at": 4_000_000_000},
        "seven_day": {"used_percentage": 92.0, "resets_at": 4_100_000_000},
    }
    monkeypatch.setattr(quota_usage, "_load_native", lambda session_id: limits)
    assert [field.name for field in fields(qp.Candidate) if "five" in field.name] == []
    assert qp._session_windows("s") == (92.0, 4_100_000_000)


@pytest.mark.feature("week-only-quota-handoff")
def test_a_spent_five_hour_window_neither_warns_nor_excludes_an_account() -> None:
    thresholds = quota_handoff.Thresholds()
    assert quota_handoff.windows(_account(1.0, 50.0), thresholds) == []
    assert quota_handoff.exclusion(_account(1.0, 50.0), thresholds) == ""


@pytest.mark.feature("week-only-quota-handoff")
def test_the_week_warning_still_fires_at_its_line() -> None:
    assert quota_handoff.windows(_account(100.0, 10.0), quota_handoff.Thresholds()) == ["week"]
    assert quota_handoff.windows(_account(1.0, 10.01), quota_handoff.Thresholds()) == []


@pytest.mark.feature("week-only-quota-handoff")
def test_the_handoff_thresholds_carry_no_five_hour_setting() -> None:
    environ = {"AGENTIHOOKS_HANDOFF_WARN_5H_PCT": "99", "AGENTIHOOKS_HANDOFF_5H_PCT": "1"}
    assert quota_handoff.Thresholds.from_env(environ) == quota_handoff.Thresholds(90)
    assert not hasattr(quota_handoff.Thresholds(), "five")
    assert not hasattr(qp, "QUOTA_WARN_5H_PCT") and not hasattr(qp, "QUOTA_HANDOFF_5H_PCT")


@pytest.mark.feature("week-only-quota-handoff")
@pytest.mark.parametrize(
    ("five_left", "week_left", "warned", "sent"),
    [
        (1.0, 50.0, [], []),
        (0.0, 15.01, [], []),
        (100.0, 15.0, [], ["sent agent the quota hurry"]),
        (100.0, 2.0, ["early quota handoff warning sent to agent"], []),
    ],
)
def test_a_claude_swarm_agent_hears_of_the_week_only(
    five_left: float, week_left: float, warned: list[str], sent: list[str]
) -> None:
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    row = AgentRecord("agent", "eng", "t1", harness="claude", account="a", state="working", started_at=1)
    store.put_agent("sw", row)
    decision = {"accounts": [asdict(_account(five_left, week_left))]}
    store.redis.set(store.key("sw", "quota-capacity"), json.dumps(decision))
    assert quota_handoff.warn("sw", store, {}) == warned
    assert quota_notice.apply("sw", store, decision) == sent
    assert len(InboxStore(store.redis).pending_items("agent")) == len(warned) + len(sent)


@pytest.mark.feature("week-only-quota-handoff")
def test_the_registered_check_passes_on_the_installed_rule() -> None:
    assert fresh_proof.CHECKS["week-only-quota-handoff"] is week_only_handoff.quiet
    assert week_only_handoff.quiet() is True


@pytest.mark.feature("week-only-quota-handoff")
def test_the_check_fails_once_the_five_hours_count_again(monkeypatch: pytest.MonkeyPatch) -> None:
    from hooks.context import quota_usage
    from scripts import claude_quota_balancer as balancer

    def always(*args: object, **kwargs: object) -> qp.Decision:
        return qp.Decision("handoff", "five", "probe", 50.0, None, qp.Candidate("other", 10.0, 0, 0.0), ())

    def five_window(session_id: str) -> tuple[float, None]:
        limits = quota_usage._load_native(session_id) or {}
        return limits["five_hour"]["used_percentage"], None

    def five_accounts(*args: object) -> list[qp.Candidate]:
        return [
            qp.Candidate(result.account, result.five_hour.used, 0, observed)
            for observed, result in balancer.cached_observations()
        ]

    def spent(account: capacity.Account, thresholds: quota_handoff.Thresholds) -> list[str]:
        return ["week"] if min(account.five_left or 0.0, account.week_left or 0.0) < 10 else []

    for owner, name, value in (
        (qp, "evaluate", always),
        (qp, "_session_windows", five_window),
        (qp, "_other_accounts", five_accounts),
        (quota_handoff, "windows", spent),
    ):
        with monkeypatch.context() as patched:
            patched.setattr(owner, name, value)
            assert week_only_handoff.quiet() is False


@pytest.mark.feature("week-only-quota-handoff")
def test_the_check_fails_once_a_spent_week_no_longer_hands_off_or_warns(monkeypatch: pytest.MonkeyPatch) -> None:
    for owner, name in ((qp, "evaluate"), (quota_handoff, "windows")):
        with monkeypatch.context() as patched:
            patched.setattr(owner, name, lambda *args: [] if name == "windows" else None)
            assert week_only_handoff.quiet() is False
