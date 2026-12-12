from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from hooks.context import account_sessions
from scripts import launch_admission as guard
from scripts.hive import account_slots
from scripts.swarm import capacity, local_slots
from scripts.swarm.store import AgentRecord
from tests.hive.test_controller_launch import setup as setup


@pytest.mark.feature("successor-launch-holds-agent-caps")
@pytest.mark.parametrize("maximum", [0, 4])
@pytest.mark.parametrize("pinned", [False, True])
def test_successor_lane_checks_and_reservations_share_effective_caps(
    monkeypatch: pytest.MonkeyPatch, maximum: int, pinned: bool
) -> None:
    store = Mock()
    store.config.return_value = SimpleNamespace(scaling="auto", caps_pinned=pinned, max_eng=2, max_agents=0)
    store.key.side_effect = lambda slug, name: f"{slug}:{name}"
    monkeypatch.setattr(capacity, "read", lambda store, slug: {"configured": {"eng": maximum}})
    scope = guard.Scope("host", "mine", "eng", "next")
    records = [("mine", AgentRecord("peer", "eng", "task"))]
    expected = min(2, maximum) if pinned else maximum
    assert guard._lane_limits(store, scope, records) == [guard.Limit("eng lane", 1, expected)]
    assert guard._budgets(store, scope, records) == (
        local_slots.Budget("mine:successor-admission:eng", "eng lane", expected, frozenset({"peer"})),
    )


@pytest.mark.feature("successor-launch-holds-agent-caps")
def test_successor_master_is_exempt_from_real_account_ceiling(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(guard, "sessions", lambda: [])
    monkeypatch.setattr(account_sessions, "local_processes", lambda: {"codex": {7: "a"}})
    env = {guard.MARK: "1", guard.MASTER: "1", "AGENTIHOOKS_HIVE_SESSION_CEILING": "0"}
    guard.check_account("codex", "a", env)


@pytest.mark.feature("successor-launch-holds-agent-caps")
@pytest.mark.parametrize("hive", [False, True])
def test_account_execution_translates_real_ceiling_refusal_before_invoke(
    monkeypatch: pytest.MonkeyPatch, hive: bool
) -> None:
    monkeypatch.setattr(guard, "sessions", lambda: [])
    monkeypatch.setattr(account_sessions, "local_processes", lambda: {"codex": {7: "a"}})
    env = {guard.MARK: "1", "AGENTIHOOKS_HIVE_SESSION_CEILING": "1"}
    if hive:
        env.update({account_slots.HIVE_ENV: "host", account_slots.EXECUTION_ENV: "next"})
    invoke = Mock()
    with pytest.raises(account_slots.Unavailable, match="^session ceiling cap: 1 of 1 agents$"):
        account_slots.execute("codex", "a", env, invoke)
    invoke.assert_not_called()


@pytest.mark.feature("successor-launch-holds-agent-caps")
def test_successor_execution_consumes_frame_before_a_later_plain_launch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(guard, "sessions", lambda: [])
    monkeypatch.setattr(account_sessions, "local_processes", lambda: {})
    env = {name: "1" for name in (guard.SESSION, guard.SWARM, guard.LANE, guard.MARK, guard.MASTER)}
    env["AGENTIHOOKS_HIVE_SESSION_CEILING"] = "1"
    env["kept"] = "yes"
    child = account_slots.execute("codex", "a", env, lambda selected: selected)
    assert not set(guard.EXPORTS).intersection(child)
    assert child["kept"] == "yes"
    monkeypatch.setattr(account_sessions, "local_processes", lambda: {"codex": {7: "a"}})
    assert account_slots.execute("codex", "a", child, lambda selected: selected) == child


@pytest.mark.feature("successor-launch-holds-agent-caps")
@pytest.mark.parametrize("newer", [False, True])
def test_failed_same_name_successor_restores_only_its_own_claims(
    setup: Any, monkeypatch: pytest.MonkeyPatch, newer: bool
) -> None:
    monkeypatch.setattr(local_slots, "live", lambda: set())
    now = 100000
    monkeypatch.setattr("scripts.swarm.lease.now_ms", lambda store: now)
    budget = local_slots.Budget("successor:reader:lane", "eng lane", 2, frozenset())
    request = local_slots.Successor("workstation", setup.config.slug, "old", 10, "old", (budget,))
    host_key, field = local_slots.key("workstation"), f"{setup.config.slug}/old"
    setup.store.redis.hset(host_key, field, now - 20)
    setup.store.redis.hset(budget.key, "old", now - 10)
    assert local_slots.claim_successor(setup.store, request) == 0
    if newer:
        setup.store.redis.hset(host_key, field, now + 1)
        setup.store.redis.hset(budget.key, "old", now + 2)
    local_slots.release_successor(setup.store, request)
    assert setup.store.redis.hget(host_key, field) == str(now + 1 if newer else now - 20)
    assert setup.store.redis.hget(budget.key, "old") == str(now + 2 if newer else now - 10)
