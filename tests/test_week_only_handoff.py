import json
import time
from dataclasses import asdict

import pytest

from hooks.context import quota_policy as qp
from scripts.inbox.store import InboxStore
from scripts.swarm import capacity, quota_handoff, quota_notice
from scripts.swarm.store import AgentRecord, RedisStore


def _evaluate(monkeypatch: pytest.MonkeyPatch, five_used: float, week_used: float) -> list[dict]:
    from hooks.context import account_sessions
    from scripts.routing import reservation
    from scripts.swarm_v2 import quota

    for name in ("AH_ROUTE_API", "AGENTIHOOKS_TARGET", "AGENTIHOOKS_AGENT_NAME"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(qp, "_session_windows", lambda session_id: (five_used, week_used, time.time() + 600, None))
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
    other = qp.Candidate("b", 99.0, 10.0, 0, time.time(), 6)
    assert qp.decide(account="a", week_used=97.9, week_reset=None, others=[other], push=False) is None
    decision = qp.decide(account="a", week_used=98.0, week_reset=None, others=[other], push=False)
    assert decision is not None
    assert (decision.action, decision.trigger, decision.target) == ("handoff", "week", other)
    assert other.routing_left == 90.0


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
