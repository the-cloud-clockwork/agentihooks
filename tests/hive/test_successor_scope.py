from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock
from uuid import UUID

import pytest

from scripts import launch_admission as guard
from scripts.hive import account_slots
from scripts.quick.member import DIR_ENV, SEAT_ENV
from scripts.swarm import local_slots
from scripts.swarm.store import AgentRecord
from tests.hive.test_controller_launch import setup as setup
from tests.store_double import StoreDouble


@pytest.mark.feature("successor-launch-holds-agent-caps")
@pytest.mark.parametrize("mode", ["explicit", "inherited", "default"])
def test_successor_scope_preserves_override_precedence_and_worker_defaults(
    monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    monkeypatch.setattr(guard, "hive_id", lambda: "host")
    env = {guard.SESSION: "old-session"}
    if mode != "default":
        env.update({"AGENTIHOOKS_SWARM": "inherited", "AGENTIHOOKS_SWARM_LANE": "ci"})
    if mode == "explicit":
        env.update({guard.SWARM: "chosen", guard.LANE: "review"})
    monkeypatch.setattr(guard, "agent_environ", lambda *args: ("", ""))
    old = SimpleNamespace(session_id="old-session", name="old", process=SimpleNamespace(pid=7))
    expected = {"explicit": ("chosen", "review"), "inherited": ("inherited", "ci"), "default": ("", "eng")}
    slug, lane = expected[mode]
    assert guard._scope(env, "next", cast(Any, [old])) == guard.Scope("host", slug, lane, "next", "old")


@pytest.mark.feature("successor-launch-holds-agent-caps")
@pytest.mark.parametrize("position", [1, 2])
@pytest.mark.parametrize("slug", ["", "mine"])
def test_quick_environment_carries_only_the_selected_seat_scope(position: int, slug: str) -> None:
    seat = SimpleNamespace(position=position, session_id="old-session")
    base = {"kept": "value", guard.LANE: "stale", guard.SWARM: "stale"}
    if slug:
        base["AGENTIHOOKS_SWARM"] = slug
    result = guard.quick_environ(base, cast(Any, seat))
    assert result == {
        **base,
        guard.SWARM: slug,
        guard.LANE: "master" if position == 1 else "eng",
        guard.SESSION: "old-session",
        guard.MARK: "1",
    }
    assert base[guard.LANE] == "stale"


@pytest.mark.feature("successor-launch-holds-agent-caps")
@pytest.mark.parametrize("prior_hive", ["host", "foreign"])
@pytest.mark.parametrize("lane", ["master", "slave", "eng"])
def test_account_identity_credits_only_the_original_execution_on_its_host(
    monkeypatch: pytest.MonkeyPatch, prior_hive: str, lane: str
) -> None:
    old = SimpleNamespace(session_id="old-session", name="old", process=SimpleNamespace(pid=17))
    read = Mock(return_value=(prior_hive, "reserved-old"))
    monkeypatch.setattr(guard, "agent_environ", read)
    env = {guard.SESSION: "old-session"}
    guard._account_identity(env, guard.Scope("host", "mine", lane, "next", "old"), cast(Any, [old]))
    assert env[account_slots.HIVE_ENV] == "host"
    assert env[account_slots.PREVIOUS_ENV] == ("reserved-old" if prior_hive == "host" else "pid:host:17")
    assert UUID(env[account_slots.EXECUTION_ENV]).hex == env[account_slots.EXECUTION_ENV]
    assert env[guard.MARK] == "1"
    assert env[guard.MASTER] == ("0" if lane == "eng" else "1")
    read.assert_called_once_with(17, (account_slots.ADMITTED_HIVE, account_slots.ADMITTED_EXECUTION))


@pytest.mark.feature("successor-launch-holds-agent-caps")
@pytest.mark.parametrize("machine", ["host", ""])
def test_a_new_execution_never_inherits_a_predecessor_reservation(machine: str) -> None:
    env = {guard.SESSION: "absent"}
    guard._account_identity(env, guard.Scope(machine, "mine", "eng", "next"), [])
    assert env[account_slots.PREVIOUS_ENV] == ""
    assert UUID(env[account_slots.EXECUTION_ENV]).hex == env[account_slots.EXECUTION_ENV]
    assert guard.predecessor({}, cast(Any, [SimpleNamespace(session_id="XXXX")])) is None


@pytest.mark.feature("successor-launch-holds-agent-caps")
@pytest.mark.parametrize("selection", ["matched", "wrong-session", "missing-seat"])
def test_quick_predecessor_requires_the_exact_folder_seat_name_and_session(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, selection: str
) -> None:
    seat = SimpleNamespace(name="next", session_id="old-session")
    swarm = Mock()
    swarm.seat.side_effect = lambda name: seat if name == "eng-2" else None
    load = Mock(return_value=swarm)
    monkeypatch.setattr(guard.quick_registry, "load", load)
    env = {DIR_ENV: str(tmp_path), guard.SESSION: "wrong" if selection == "wrong-session" else "old-session"}
    if selection != "missing-seat":
        env[SEAT_ENV] = "eng-2"
    assert guard._quick_predecessor(env, "next") == ("next" if selection == "matched" else "")
    load.assert_called_once_with(tmp_path)
    swarm.seat.assert_called_once_with("" if selection == "missing-seat" else "eng-2")


@pytest.mark.feature("successor-launch-holds-agent-caps")
@pytest.mark.parametrize("total", [0, 3])
def test_lane_and_total_budgets_keep_their_own_swarm_members_and_keys(total: int) -> None:
    store = Mock()
    store.redis = StoreDouble()
    store.config.return_value = SimpleNamespace(max_eng=2, max_agents=total)
    store.key.side_effect = lambda slug, name: f"{slug}:{name}"
    scope = guard.Scope("host", "mine", "eng", "next")
    records = [
        ("mine", AgentRecord("worker", "eng", "task")),
        ("mine", AgentRecord("ci-worker", "ci", "task")),
        ("mine", AgentRecord("master", "master", "")),
        ("other", AgentRecord("foreign", "eng", "task")),
    ]
    expected = [local_slots.Budget("mine:successor-admission:eng", "eng lane", 2, frozenset({"worker"}))]
    if total:
        expected.append(
            local_slots.Budget(
                "mine:successor-admission:total", "swarm max agents", 3, frozenset({"worker", "ci-worker", "master"})
            )
        )
    assert guard._budgets(store, scope, records) == tuple(expected)
    store.config.assert_called_once_with("mine")
    store.key.assert_called_once_with("mine", "successor-admission")
    store.config.reset_mock()
    limits = guard._lane_limits(store, scope, records)
    assert limits == [guard.Limit("eng lane", 1, 2), *([guard.Limit("swarm max agents", 3, 3)] if total else [])]
    store.config.assert_called_with("mine")


@pytest.mark.feature("successor-launch-holds-agent-caps")
@pytest.mark.parametrize("mode", ["matched", "unmatched", "quick"])
def test_dry_run_discovers_only_its_own_process_and_never_reserves_a_slot(
    setup: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, mode: str
) -> None:
    from scripts.profiles import binding

    live = [
        SimpleNamespace(name="other", session_id="other-session", process=SimpleNamespace(pid=8)),
        SimpleNamespace(name="old", session_id="old-session", process=SimpleNamespace(pid=7)),
    ]
    process = Mock(return_value=(99 if mode == "unmatched" else 7, "", "", ""))
    monkeypatch.setattr(binding, "process", process)
    connect = Mock(return_value=setup.store)
    monkeypatch.setattr(guard, "connect", connect)
    monkeypatch.setattr(guard, "sessions", lambda: live)
    monkeypatch.setattr(guard, "hive_id", lambda: "host")
    monkeypatch.setattr(guard, "agent_environ", lambda pid, names: ("", ""))
    monkeypatch.setattr(guard, "_host_limits", Mock(return_value=([guard.Limit("hive room", 0, 2)], 2)))
    monkeypatch.setattr(local_slots, "live", lambda: set())
    claim = Mock(wraps=local_slots.claim_successor)
    monkeypatch.setattr(local_slots, "claim_successor", claim)
    env = {guard.SWARM: setup.config.slug, guard.LANE: "eng"}
    if mode == "quick":
        env[DIR_ENV] = str(tmp_path)
    guard.check(env, "next", "claude", dry_run=True)
    assert env.get(guard.SESSION) == ("old-session" if mode == "matched" else None)
    assert process.call_count == (0 if mode == "quick" else 1)
    connect.assert_called_once_with(env)
    assert claim.call_args.kwargs == {"dry_run": True}
    assert setup.store.redis.hgetall(local_slots.key("host")) == {}
    request = claim.call_args.args[1]
    assert request.budgets
    assert request.predecessor == ("old" if mode == "matched" else "")


@pytest.mark.feature("successor-launch-holds-agent-caps")
def test_a_last_moment_host_refusal_names_the_local_cap_without_exporting_admission(
    setup: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(guard, "connect", lambda env: setup.store)
    monkeypatch.setattr(guard, "sessions", lambda: [])
    monkeypatch.setattr(guard, "hive_id", lambda: "host")
    monkeypatch.setattr(guard, "_host_limits", lambda *args: ([guard.Limit("hive room", 0, 2)], 2))
    monkeypatch.setattr(local_slots, "claim_successor", lambda *args, **kwargs: 2)
    env = {guard.SESSION: "absent", guard.SWARM: setup.config.slug, guard.LANE: "eng"}
    with pytest.raises(RuntimeError, match="local slots cap: 2 of 2 agents"):
        guard.check(env, "next", "claude")
    assert guard.MARK not in env


@pytest.mark.feature("successor-launch-holds-agent-caps")
def test_quick_relaunch_checks_the_exact_harness_folder_and_dry_run_before_start(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from scripts.quick import launch, registry

    seat = registry.Seat(2, "eng-1", "%2", "codex", "next", "old-session", registry.PENDING)
    swarm = registry.Swarm("quick", str(tmp_path), (seat,))
    monkeypatch.setattr(registry, "take", lambda *args: seat)
    monkeypatch.setattr(registry, "load", lambda *args: swarm)
    monkeypatch.setattr(registry, "set_state", Mock())
    monkeypatch.setattr(launch, "exited", lambda *args, **kwargs: [])
    monkeypatch.setattr(launch, "ready", lambda *args, **kwargs: True)
    check = Mock()
    monkeypatch.setattr(guard, "check", check)
    start = Mock(return_value=0)
    base = {"kept": "value", "AGENTIHOOKS_SWARM": "mine"}
    assert launch.relaunch(tmp_path, seat.seat, base, bare=lambda pane: True, start=start) == "started"
    checked = guard.quick_environ({**base, DIR_ENV: str(tmp_path), SEAT_ENV: seat.seat}, seat)
    check.assert_called_once_with(checked, "next", "codex", dry_run=True)
    start.assert_called_once()
