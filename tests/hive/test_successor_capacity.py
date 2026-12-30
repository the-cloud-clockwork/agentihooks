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


def full_host(setup: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(guard, "connect", lambda env: setup.store)
    monkeypatch.setattr(guard, "agent_environ", lambda *args: ("", ""))
    monkeypatch.setattr(guard, "hive_id", lambda: "workstation")
    monkeypatch.setattr(local_slots, "live", lambda: {"old", "peer"})
    monkeypatch.setattr(guard.registry, "show", lambda *args: {"max_agents": 2})
    monkeypatch.setattr(guard.headroom, "read", lambda *args: None)
    monkeypatch.setattr(
        guard.headroom,
        "measure",
        lambda *args, **kwargs: {"cpus": 2, "load5": 2.0, "available_mb": 0, "total_mb": 1024},
    )


@pytest.mark.feature("successor-launch-holds-agent-caps")
@pytest.mark.parametrize("replacement", [False, True])
def test_quick_relaunch_checks_a_full_host_and_credits_only_its_registered_seat(
    setup: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Any, replacement: bool
) -> None:
    from scripts.quick import launch, registry

    full_host(setup, monkeypatch)
    name = "old" if replacement else "new"
    seat = registry.Seat(2, "eng-1", "%2", "claude", name, "old-session", registry.PENDING)
    swarm = registry.Swarm("quick", str(tmp_path), (seat,))
    monkeypatch.setattr(guard, "sessions", lambda: [])
    monkeypatch.setattr(registry, "take", lambda *args: seat)
    monkeypatch.setattr(registry, "load", lambda *args: swarm)
    monkeypatch.setattr(registry, "set_state", Mock())
    monkeypatch.setattr(launch, "exited", lambda *args, **kwargs: [])
    monkeypatch.setattr(launch, "ready", lambda *args, **kwargs: True)
    start = Mock(return_value=0)
    base = {"AGENTIHOOKS_SWARM": setup.config.slug}
    result = launch.relaunch(tmp_path, seat.seat, base, bare=lambda pane: True, start=start)
    if replacement:
        assert result == "started"
        start.assert_called_once()
    else:
        assert "cap:" in result
        start.assert_not_called()


@pytest.mark.feature("successor-launch-holds-agent-caps")
@pytest.mark.parametrize("replacement", [False, True])
def test_handoff_dry_run_checks_a_full_host_and_credits_only_a_live_predecessor(
    setup: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Any, replacement: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    from pathlib import Path

    from scripts import init_agent

    full_host(setup, monkeypatch)
    monkeypatch.setattr(
        guard,
        "sessions",
        lambda: [
            SimpleNamespace(session_id="old-session", name="old", target="claude", process=SimpleNamespace(pid=7))
        ],
    )
    monkeypatch.setattr(init_agent, "_handoff_agent", lambda *args: "claude")
    monkeypatch.setattr(init_agent, "_handoff_exclude", lambda *args: "a")
    monkeypatch.setattr(init_agent, "_bind_brain", lambda *args: None)
    monkeypatch.setattr(init_agent, "_prepare_profile", lambda args, agent, extra, env: extra)
    launcher = Mock(return_value=(Path(tmp_path / "launcher.sh"), None))
    monkeypatch.setattr(init_agent, "_write_launcher", launcher)
    monkeypatch.setattr(init_agent, "_select_host", lambda *args: ("linux", True))
    monkeypatch.setattr(init_agent, "_launch_command", lambda *args: ("linux", ["terminal"]))
    env = {"HOME": str(tmp_path), "CLAUDE_CODE_SESSION_ID": "old-session" if replacement else "absent"}
    result = init_agent.main(["--handoff", "--dry-run", "--dir", str(tmp_path), "--prompt", "handoff"], env)
    if replacement:
        assert result == 0
        assert "status=dry-run" in capsys.readouterr().out
        launcher.assert_called_once()
    else:
        assert result == 2
        assert "cap:" in capsys.readouterr().err
        launcher.assert_not_called()


@pytest.mark.feature("successor-launch-holds-agent-caps")
@pytest.mark.parametrize("admitted_hive", ["workstation", "foreign", ""])
@pytest.mark.parametrize("success", [False, True])
def test_real_successor_admission_sets_a_fresh_account_identity_and_owns_failure_cleanup(
    setup: Any, monkeypatch: pytest.MonkeyPatch, admitted_hive: str, success: bool
) -> None:
    full_host(setup, monkeypatch)
    old = SimpleNamespace(session_id="old-session", name="old", process=SimpleNamespace(pid=7))
    monkeypatch.setattr(guard, "sessions", lambda: [old])
    monkeypatch.setattr(guard, "agent_environ", lambda *args: (admitted_hive, "old-execution"))
    env = {guard.SESSION: "old-session"}
    try:
        guard.check(env, "next", "claude")
        assert env[account_slots.HIVE_ENV] == "workstation"
        assert env[account_slots.EXECUTION_ENV] not in ("", "old-execution")
        expected = "old-execution" if admitted_hive == "workstation" else "pid:workstation:7"
        assert env[account_slots.PREVIOUS_ENV] == expected
        assert env[guard.MARK] == "1"
        assert env[guard.MASTER] == "0"
        guard.finish(success)
        assert bool(setup.store.redis.hget(local_slots.key("workstation"), "/next")) == success
        assert guard.CURRENT.get() is None
    finally:
        guard.finish(False)


@pytest.mark.feature("successor-launch-holds-agent-caps")
def test_successor_exec_exposes_its_reservation_without_leaking_the_launch_frame(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bus, slots = Mock(), Mock()
    monkeypatch.setattr(BusConfig, "from_environ", lambda: BusConfig())
    monkeypatch.setattr("scripts.events.factory.open_bus", lambda config: bus)
    monkeypatch.setattr(account_slots, "_slots", lambda *args: slots)
    monkeypatch.setattr(guard, "check_account", lambda *args: None)
    slots.launch.side_effect = lambda execution, harness, account, invoke, **kwargs: invoke(account)
    env = {
        guard.MARK: "1",
        account_slots.HIVE_ENV: "host",
        account_slots.EXECUTION_ENV: "next",
        account_slots.PREVIOUS_ENV: "old",
    }
    child = account_slots.execute("claude", "a", env, lambda selected: selected)
    assert child == {account_slots.ADMITTED_HIVE: "host", account_slots.ADMITTED_EXECUTION: "next"}
    bus.close.assert_called_once()


@pytest.mark.feature("successor-launch-holds-agent-caps")
def test_a_refused_successor_account_names_the_session_cap_without_invoking_the_harness(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bus, slots, invoke = Mock(), Mock(), Mock()
    monkeypatch.setattr(BusConfig, "from_environ", lambda: BusConfig())
    monkeypatch.setattr("scripts.events.factory.open_bus", lambda config: bus)
    monkeypatch.setattr(account_slots, "_slots", lambda *args: slots)
    monkeypatch.setattr(guard, "check_account", lambda *args: None)
    slots.launch.side_effect = account_slots.Unavailable("No account slot available")
    env = {guard.MARK: "1", account_slots.HIVE_ENV: "host", account_slots.EXECUTION_ENV: "next"}
    with pytest.raises(account_slots.Unavailable, match="No account slot available"):
        account_slots.execute("claude", "a", env, invoke)
    invoke.assert_not_called()
    bus.close.assert_called_once()


@pytest.mark.feature("successor-launch-holds-agent-caps")
@pytest.mark.parametrize("registered", [False, True])
def test_a_live_quick_successor_counts_after_pending_claims_are_gone_without_counting_a_ledger_agent_twice(
    setup: Any, monkeypatch: pytest.MonkeyPatch, registered: bool
) -> None:
    slug = setup.config.slug
    old = SimpleNamespace(session_id="quick-session", name="quick", target="claude", process=SimpleNamespace(pid=7))
    monkeypatch.setattr(guard, "connect", lambda env: setup.store)
    monkeypatch.setattr(guard, "sessions", lambda: [old])
    monkeypatch.setattr(guard, "agent_environ", lambda *args: (slug, "eng"))
    monkeypatch.setattr(guard, "hive_id", lambda: "workstation")
    monkeypatch.setattr(
        guard, "_host_limits", lambda *args: ([guard.Limit("local slots", 1, 10), guard.Limit("hive room", 0, 10)], 10)
    )
    monkeypatch.setattr(local_slots, "live", lambda: {"quick"})
    monkeypatch.setattr(
        setup.store, "config", lambda name: SimpleNamespace(max_eng=2 if registered else 1, max_agents=0)
    )
    record = AgentRecord("quick", "eng", "task", hive="workstation")
    monkeypatch.setattr(setup.store, "agents", lambda name: [record] if registered else [])
    env = {guard.SWARM: slug, guard.LANE: "eng", guard.SESSION: "not-a-predecessor"}
    if registered:
        guard.check(env, "next", "claude", dry_run=True)
    else:
        with pytest.raises(RuntimeError, match="eng lane cap"):
            guard.check(env, "next", "claude", dry_run=True)
