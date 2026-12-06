from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock

import pytest

from hooks.context import account_sessions
from scripts import launch_admission as guard
from scripts.events.bus import Bus
from scripts.events.config import BusConfig
from scripts.events.memory import open_bus
from scripts.hive import account_slots, daemon
from scripts.swarm import local_slots
from scripts.swarm.store import AgentRecord
from tests.hive.test_controller_launch import setup as setup


@pytest.mark.feature("successor-launch-holds-agent-caps")
@pytest.mark.parametrize("old", ["old", "other", ""])
def test_atomic_host_claim_credits_only_the_named_predecessor(
    setup: Any, monkeypatch: pytest.MonkeyPatch, old: str
) -> None:
    monkeypatch.setattr(local_slots, "live", lambda: {"old", "peer"})
    request = local_slots.Successor("workstation", setup.config.slug, "new", 2, old)
    used = local_slots.claim_successor(setup.store, request)
    assert used == (1 if old == "old" else 2)
    assert bool(setup.store.redis.hgetall(local_slots.key("workstation"))) == (old == "old")


@pytest.mark.feature("successor-launch-holds-agent-caps")
@pytest.mark.parametrize("old_slug,old_lane", [("mine", "eng"), ("other", "eng"), ("mine", "ci")])
def test_lane_replacement_credit_stays_in_its_swarm_and_lane(old_slug: str, old_lane: str) -> None:
    store = Mock()
    store.config.return_value = SimpleNamespace(max_eng=1, max_agents=0)
    scope = guard.Scope("host", "mine", "eng", "next", "old")
    records = [("mine", AgentRecord("peer", "eng", "task")), (old_slug, AgentRecord("old", old_lane, "prior"))]
    limits = guard._lane_limits(store, scope, records)
    if old_slug == "mine" and old_lane == "eng":
        assert limits == [guard.Limit("eng lane", 2, 1, 1)]
    else:
        assert limits == [guard.Limit("eng lane", 1, 1, 0)]
    with pytest.raises(RuntimeError, match="eng lane"):
        guard.require_room(limits)


@pytest.mark.feature("successor-launch-holds-agent-caps")
@pytest.mark.parametrize("target,account", [("claude", "a"), ("codex", "a"), ("claude", "b")])
def test_session_credit_requires_the_same_harness_and_account(
    monkeypatch: pytest.MonkeyPatch, target: str, account: str
) -> None:
    old = SimpleNamespace(session_id="old", target=target, process=SimpleNamespace(pid=7))
    monkeypatch.setattr(guard, "sessions", lambda: [old])
    monkeypatch.setattr(account_sessions, "local_processes", lambda: {"claude": {7: account, 8: "a"}})
    env = {guard.MARK: "1", guard.SESSION: "old", session_ceiling(): "2"}
    if target == "claude" and account == "a":
        guard.check_account("claude", "a", env)
    elif account == "b":
        guard.check_account("claude", "a", env)
    else:
        with pytest.raises(RuntimeError, match="session ceiling"):
            guard.check_account("claude", "a", env)


def session_ceiling() -> str:
    return "AGENTIHOOKS_HIVE_SESSION_CEILING"


@pytest.mark.feature("successor-launch-holds-agent-caps")
def test_account_reservation_at_capacity_swaps_but_cannot_add_an_execution() -> None:
    report = {"slots": [{"harness": "claude", "account": "a", "cap": 1}], "sessions": {"claude:a": 0}}
    bus = open_bus(BusConfig())
    try:
        slots = account_slots.Slots(cast(Bus, bus), "host", lambda: report)
        assert slots.take("old", "claude", "a") == "a"
        assert slots.take("old", "claude", "a") == "a"
        assert slots.take("new", "claude", "a") is None
        report["slots"][0]["cap"] = 0
        assert slots.take("old", "claude", "a") is None
    finally:
        bus.close()


@pytest.mark.feature("successor-launch-holds-agent-caps")
def test_standalone_reservation_is_observed_once_and_a_foreign_one_is_ignored(
    setup: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("scripts.terminate_agent.sessions", lambda: [])
    monkeypatch.setattr(
        "scripts.terminate_agent.agent_environ",
        lambda pid, keys: ("host", "execution") if pid in (1, 2) else ("foreign", "execution"),
    )
    observed = daemon._executions(setup.store.redis, "host", {"claude": {1: "a", 2: "a", 3: "b"}})
    assert observed == {"claude:a": ["execution"]}


@pytest.mark.feature("successor-launch-holds-agent-caps")
def test_refused_handoff_does_not_launch_or_retire_its_predecessor(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    from scripts import init_agent

    monkeypatch.setattr(guard, "check", Mock(side_effect=RuntimeError("local slots cap")))
    monkeypatch.setattr(init_agent, "_handoff_agent", lambda *args: "claude")
    monkeypatch.setattr(init_agent, "_handoff_exclude", lambda *args: "a")
    launch, retire = Mock(), Mock()
    monkeypatch.setattr(init_agent, "_write_launcher", launch)
    monkeypatch.setattr(init_agent, "_mark_handoff", retire)
    result = init_agent.main(["--handoff", "--dir", str(tmp_path), "--prompt", "handoff"], {"HOME": str(tmp_path)})
    assert result == 2
    launch.assert_not_called()
    retire.assert_not_called()


@pytest.mark.feature("successor-launch-holds-agent-caps")
@pytest.mark.parametrize("cap_name", ["eng lane", "swarm max agents"])
def test_concurrent_pending_successors_share_the_last_lane_or_swarm_slot(
    setup: Any, monkeypatch: pytest.MonkeyPatch, cap_name: str
) -> None:
    from concurrent.futures import ThreadPoolExecutor

    monkeypatch.setattr(local_slots, "live", lambda: set())
    budget = local_slots.Budget("successor:test:budget", cap_name, 1, frozenset())

    def attempt(name: str) -> str:
        request = local_slots.Successor("workstation", setup.config.slug, name, 10, budgets=(budget,))
        try:
            local_slots.claim_successor(setup.store, request)
        except RuntimeError as exc:
            return str(exc)
        return "started"

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(attempt, ("first", "second")))
    assert results.count("started") == 1
    assert sum(result.startswith(f"{cap_name} cap:") for result in results) == 1


@pytest.mark.feature("successor-launch-holds-agent-caps")
def test_failed_launch_releases_only_its_host_lane_and_swarm_reservations(
    setup: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(local_slots, "live", lambda: set())
    budgets = tuple(
        local_slots.Budget(f"successor:test:{name}", name, 3, frozenset()) for name in ("eng lane", "swarm max agents")
    )
    for name in ("peer", "failed"):
        request = local_slots.Successor("workstation", setup.config.slug, name, 10, budgets=budgets)
        local_slots.claim_successor(setup.store, request)
    guard.CURRENT.set((setup.store, request))
    guard.finish(False)
    assert set(setup.store.redis.hgetall(local_slots.key("workstation"))) == {f"{setup.config.slug}/peer"}
    for budget in budgets:
        assert set(setup.store.redis.hgetall(budget.key)) == {"peer"}
    assert guard.CURRENT.get() is None


@pytest.mark.feature("successor-launch-holds-agent-caps")
def test_an_unplaced_workstation_record_is_not_a_hive_occupant(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(guard.hive_scope, "member", lambda: "hive")
    assert not guard._host_member(AgentRecord("workstation", "eng", "task"), "hive")
    assert guard._host_member(AgentRecord("local", "eng", "task", hive="hive"), "hive")
    assert not guard._host_member(AgentRecord("foreign", "eng", "task", hive="other"), "hive")


@pytest.mark.feature("successor-launch-holds-agent-caps")
def test_account_swap_moves_the_reservation_and_failure_restores_the_predecessor() -> None:
    report = {"slots": [{"harness": "claude", "account": "a", "cap": 1}], "sessions": {"claude:a": 0}}
    bus = open_bus(BusConfig())
    try:
        slots = account_slots.Slots(cast(Bus, bus), "host", lambda: report)
        assert slots.take("old", "claude", "a") == "a"
        assert slots.take("next", "claude", "a", previous="old") == "a"
        assert slots.take("extra", "claude", "a", previous="old") is None
        slots.release("next", "claude", "a", previous="old")
        assert slots.take("old", "claude", "a") == "a"
        assert slots.take("other", "claude", "a") is None
    finally:
        bus.close()
