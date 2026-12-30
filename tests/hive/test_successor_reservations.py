import json
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock

import pytest

from scripts import launch_admission as guard
from scripts.events.bus import Bus
from scripts.events.config import BusConfig
from scripts.events.memory import open_bus
from scripts.hive import account_slots
from scripts.swarm import local_slots
from scripts.swarm.store import AgentRecord
from tests.hive.test_controller_launch import setup as setup
from tests.store_double import StoreDouble


@pytest.mark.feature("successor-launch-holds-agent-caps")
@pytest.mark.parametrize("result", [0, 7, None])
def test_attempt_preserves_result_arguments_and_releases_only_failed_claims(
    setup: Any, monkeypatch: pytest.MonkeyPatch, result: int | None
) -> None:
    monkeypatch.setattr(local_slots, "live", lambda: set())
    budget = local_slots.Budget("successor:attempt", "eng lane", 1, frozenset())
    request = local_slots.Successor("workstation", setup.config.slug, "next", 1, budgets=(budget,))
    assert local_slots.claim_successor(setup.store, request) == 0
    guard.CURRENT.set((setup.store, request))

    @guard.attempt
    def launch(value: str, *, named: str) -> int:
        assert (value, named) == ("positional", "keyword")
        if result is None:
            raise RuntimeError("launch rejected")
        return result

    assert launch.__name__ == "launch"
    if result is None:
        with pytest.raises(RuntimeError, match="launch rejected"):
            launch("positional", named="keyword")
    else:
        assert launch("positional", named="keyword") == result
    assert guard.CURRENT.get() is None
    assert bool(setup.store.redis.hgetall(local_slots.key("workstation"))) == (result == 0)
    assert bool(setup.store.redis.hgetall(budget.key)) == (result == 0)


@pytest.mark.feature("successor-launch-holds-agent-caps")
@pytest.mark.parametrize("old_lane", ["eng", "ci", "plan", "review"])
def test_total_cap_limits_mixed_lanes_and_credits_the_verified_worker(old_lane: str) -> None:
    store = Mock()
    store.redis = StoreDouble()
    store.key.side_effect = lambda slug, name: f"{slug}:{name}"
    store.config.return_value = SimpleNamespace(max_eng=5, max_agents=3)
    records = [
        ("mine", AgentRecord("old", old_lane, "prior")),
        ("mine", AgentRecord("peer", "ci", "task")),
        ("other", AgentRecord("foreign", "eng", "task")),
        ("mine", AgentRecord("master", "master", "")),
    ]
    swap = guard._lane_limits(store, guard.Scope("host", "mine", "eng", "next", "old"), records)
    assert swap[-1] == guard.Limit("swarm max agents", 3, 3, 1)
    guard.require_room(swap)
    added = guard._lane_limits(store, guard.Scope("host", "mine", "eng", "extra"), records)
    with pytest.raises(RuntimeError, match="swarm max agents cap: 3 of 3 agents"):
        guard.require_room(added)


@pytest.mark.feature("successor-launch-holds-agent-caps")
def test_a_failed_master_swap_restores_its_original_reservation_and_expiry() -> None:
    report = {"slots": [{"harness": "claude", "account": "a", "cap": 1}], "sessions": {"claude:a": 0}}
    bus = open_bus(BusConfig())
    clock = [1000]
    try:
        slots = account_slots.Slots(cast(Bus, bus), "host", lambda: report, lambda: clock[0])
        assert slots.take("old", "claude", "a", master=True) == "a"
        assert slots.take("next", "claude", "a", master=True, previous="old") == "a"
        clock[0] += 100
        slots.release("next", "claude", "a", previous="old")
        entry = bus.state("account-slots").get(account_slots.key("claude", "a"))
        assert entry is not None
        holders = json.loads(entry.value)["holders"]
        assert holders == {"old": {"hive": "host", "expires_ms": clock[0] + account_slots.TTL_MS, "master": True}}
        assert slots.take("second-master", "claude", "a", master=True) is None
        report["slots"][0]["cap"] = 0
        assert slots.take("old", "claude", "a", master=True) is None
    finally:
        bus.close()


@pytest.mark.feature("successor-launch-holds-agent-caps")
@pytest.mark.parametrize("previous", ["", "wrong", "old"])
def test_account_release_restores_only_the_matching_predecessor(previous: str) -> None:
    report = {"slots": [{"harness": "claude", "account": "a", "cap": 1}], "sessions": {"claude:a": 0}}
    bus = open_bus(BusConfig())
    try:
        slots = account_slots.Slots(cast(Bus, bus), "host", lambda: report)
        assert slots.take("old", "claude", "a") == "a"
        assert slots.take("next", "claude", "a", previous="old") == "a"
        slots.release("next", "claude", "a", previous=previous)
        entry = bus.state("account-slots").get(account_slots.key("claude", "a"))
        assert entry is not None
        assert set(json.loads(entry.value)["holders"]) == ({"old"} if previous == "old" else set())
    finally:
        bus.close()


@pytest.mark.feature("successor-launch-holds-agent-caps")
def test_successor_execution_reads_the_original_hive_and_checks_the_chosen_account(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bus, slots = Mock(), Mock()
    check = Mock()
    reading = Mock(return_value={"report": "original hive"})
    monkeypatch.setattr(BusConfig, "from_environ", lambda: BusConfig())
    monkeypatch.setattr("scripts.events.factory.open_bus", lambda config: bus)
    monkeypatch.setattr(guard, "check_account", check)
    monkeypatch.setattr(account_slots, "_reading", reading)

    def select(actual_bus: Any, backend: str, hive: str, read: Any, environ: Any) -> Any:
        assert actual_bus is bus
        assert backend == "memory"
        assert hive == "host"
        assert read() == {"report": "original hive"}
        return slots

    monkeypatch.setattr(account_slots, "_slots", select)
    slots.launch.side_effect = lambda execution, harness, account, invoke, **kwargs: invoke(account)
    env = {
        guard.MARK: "1",
        account_slots.HIVE_ENV: "host",
        account_slots.EXECUTION_ENV: "next",
        account_slots.PREVIOUS_ENV: "old",
    }
    child = account_slots.execute("claude", "a", env, lambda selected: selected)
    check.assert_called_once_with("claude", "a", env)
    reading.assert_called_once_with("host", "old")
    assert child == {account_slots.ADMITTED_HIVE: "host", account_slots.ADMITTED_EXECUTION: "next"}
    args, kwargs = slots.launch.call_args
    assert args[:3] == ("next", "claude", "a")
    assert kwargs == {"master": False, "previous": "old"}
    bus.close.assert_called_once()


@pytest.mark.feature("successor-launch-holds-agent-caps")
@pytest.mark.parametrize("observed", [False, True])
def test_a_live_unreserved_predecessor_credits_exactly_one_successor(observed: bool) -> None:
    report = {
        "slots": [{"harness": "claude", "account": "a", "cap": 1}],
        "sessions": {"claude:a": 1},
    }
    if observed:
        report["sessions"]["_executions"] = {"claude:a": ["live-old"]}
    bus = open_bus(BusConfig())
    try:
        slots = account_slots.Slots(cast(Bus, bus), "host", lambda: report)
        assert slots.take("unknown", "claude", "a", previous="missing") is None
        assert slots.take("next", "claude", "a", previous="live-old") == ("a" if observed else None)
        assert slots.take("duplicate", "claude", "a", previous="live-old") is None
    finally:
        bus.close()


@pytest.mark.feature("successor-launch-holds-agent-caps")
def test_a_worker_cannot_claim_a_master_as_its_predecessor() -> None:
    report = {"slots": [{"harness": "claude", "account": "a", "cap": 1}], "sessions": {"claude:a": 0}}
    bus = open_bus(BusConfig())
    try:
        slots = account_slots.Slots(cast(Bus, bus), "host", lambda: report)
        assert slots.take("master", "claude", "a", master=True) == "a"
        assert slots.take("worker", "claude", "a", previous="master") == "a"
        entry = bus.state("account-slots").get(account_slots.key("claude", "a"))
        assert entry is not None
        assert set(json.loads(entry.value)["holders"]) == {"master", "worker"}
    finally:
        bus.close()


@pytest.mark.feature("successor-launch-holds-agent-caps")
def test_local_account_report_identifies_only_the_requested_live_execution(monkeypatch: pytest.MonkeyPatch) -> None:
    from hooks.context import account_sessions
    from scripts.hive import daemon
    from scripts.swarm import store

    processes = {"claude": {7: "a", 8: "b"}, "codex": {9: "c"}}
    monkeypatch.setattr(account_sessions, "local_processes", lambda: processes)
    observed = Mock(return_value={"sessions": {"claude:a": 1, "claude:b": 1, "codex:c": 1}})
    executions = Mock(return_value={"claude:b": ["stored"]})
    connect = Mock()
    monkeypatch.setattr(daemon, "observe", observed)
    monkeypatch.setattr(daemon, "_executions", executions)
    monkeypatch.setattr(daemon, "adopt_caps", Mock())
    monkeypatch.setattr(store, "connect", connect)
    report = account_slots._reading("host", "pid:host:7")
    assert report["sessions"]["_executions"] == {"claude:a": ["pid:host:7"], "claude:b": ["stored"]}
    observed.assert_called_once_with(processes=processes)
    executions.assert_called_once_with(connect.return_value.redis, "host", processes)


@pytest.mark.feature("successor-launch-holds-agent-caps")
def test_handoff_passes_the_reserved_execution_to_the_successor(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts import init_agent

    check = Mock()
    monkeypatch.setattr(guard, "check", check)
    args = init_agent.argparse.Namespace(handoff=True, dry_run=False, execution="reserved-next")
    env = {"preserved": "value"}
    init_agent._check_successor(args, env, "next", "codex")
    check.assert_called_once_with(env, "next", "codex", dry_run=False)
    assert env == {"preserved": "value", guard.MARK: "1", account_slots.EXECUTION_ENV: "reserved-next"}


@pytest.mark.feature("successor-launch-holds-agent-caps")
@pytest.mark.parametrize("fails", [False, True])
def test_account_launch_transfers_and_restores_the_original_holder(fails: bool) -> None:
    report = {"slots": [{"harness": "claude", "account": "a", "cap": 1}], "sessions": {"claude:a": 0}}
    bus = open_bus(BusConfig())
    try:
        slots = account_slots.Slots(cast(Bus, bus), "host", lambda: report)
        assert slots.take("old", "claude", "a") == "a"

        def invoke(account: str) -> str:
            assert account == "a"
            if fails:
                raise RuntimeError("launch failed")
            return "started"

        if fails:
            with pytest.raises(RuntimeError, match="launch failed"):
                slots.launch("next", "claude", "a", invoke, previous="old")
        else:
            assert slots.launch("next", "claude", "a", invoke, previous="old") == "started"
        entry = bus.state("account-slots").get(account_slots.key("claude", "a"))
        assert entry is not None
        assert set(json.loads(entry.value)["holders"]) == ({"old"} if fails else {"next"})
    finally:
        bus.close()


@pytest.mark.feature("successor-launch-holds-agent-caps")
def test_remote_reservations_forward_exact_predecessor_identity() -> None:
    ask = Mock(return_value="a")
    report = {"slots": [], "sessions": {}}
    remote = account_slots.Remote(ask, "host", lambda: report)
    assert remote.take("next", "claude", "a", previous="old") == "a"
    ask.assert_called_once_with(
        {
            "op": "take",
            "hive": "host",
            "execution": "next",
            "harness": "claude",
            "preferred": "a",
            "report": report,
            "previous": "old",
        }
    )
    ask.reset_mock()
    remote.release("next", "claude", "a", previous="old")
    ask.assert_called_once_with(
        {
            "op": "release",
            "hive": "host",
            "execution": "next",
            "harness": "claude",
            "account": "a",
            "previous": "old",
        }
    )


@pytest.mark.feature("successor-launch-holds-agent-caps")
def test_multiple_observed_successors_cannot_reuse_a_predecessor_while_account_has_room() -> None:
    report = {
        "slots": [{"harness": "claude", "account": "a", "cap": 4}],
        "sessions": {"claude:a": 2, "_executions": {"claude:a": ["live-old"]}},
    }
    bus = open_bus(BusConfig())
    try:
        slots = account_slots.Slots(cast(Bus, bus), "host", lambda: report)
        assert slots.take("next", "claude", "a", previous="live-old") == "a"
        assert slots.take("independent", "claude", "a", previous="live-old") == "a"
        entry = bus.state("account-slots").get(account_slots.key("claude", "a"))
        assert entry is not None
        holders = json.loads(entry.value)["holders"]
        assert holders["next"]["previous"] == "live-old"
        assert "previous" not in holders["independent"]
        assert slots.take("extra", "claude", "a", previous="live-old") is None
    finally:
        bus.close()


@pytest.mark.feature("successor-launch-holds-agent-caps")
def test_master_execution_remains_exempt_when_its_launch_frame_is_consumed(monkeypatch: pytest.MonkeyPatch) -> None:
    bus, slots = Mock(), Mock()
    monkeypatch.setattr(BusConfig, "from_environ", lambda: BusConfig())
    monkeypatch.setattr("scripts.events.factory.open_bus", lambda config: bus)
    monkeypatch.setattr(guard, "check_account", lambda *args: None)
    monkeypatch.setattr(account_slots, "_slots", lambda *args: slots)
    slots.launch.side_effect = lambda execution, harness, account, invoke, **kwargs: invoke(account)
    env = {guard.MARK: "1", guard.MASTER: "1", account_slots.HIVE_ENV: "host", account_slots.EXECUTION_ENV: "next"}
    assert account_slots.execute("claude", "a", env, lambda child: guard.MASTER in child) is False
    assert slots.launch.call_args.kwargs == {"master": True}


@pytest.mark.feature("successor-launch-holds-agent-caps")
def test_already_counted_processes_do_not_hide_later_standalone_successors(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts import terminate_agent
    from scripts.hive import daemon

    read = Mock(return_value=("host", "standalone-next"))
    monkeypatch.setattr(terminate_agent, "agent_environ", read)
    processes = {"claude": {7: "a", 8: "a"}}
    assert daemon._standalone_executions(processes, "host", {("claude", 7)}, {"claude:a": ["counted"]}) == {
        "claude:a": ["counted", "standalone-next"]
    }
    read.assert_called_once_with(8, (account_slots.ADMITTED_HIVE, account_slots.ADMITTED_EXECUTION))


@pytest.mark.feature("successor-launch-holds-agent-caps")
def test_quick_init_consumes_admission_even_without_the_handoff_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts import init_agent

    check = Mock()
    monkeypatch.setattr(guard, "check", check)
    env = {guard.MARK: "1"}
    args = init_agent.argparse.Namespace(handoff=False, dry_run=True, execution="")
    init_agent._check_successor(args, env, "quick-next", "claude")
    check.assert_called_once_with(env, "quick-next", "claude", dry_run=True)


@pytest.mark.feature("successor-launch-holds-agent-caps")
@pytest.mark.parametrize("operation", ["take", "launch", "release"])
def test_omitting_a_predecessor_never_credits_or_restores_an_existing_execution(operation: str) -> None:
    report = {"slots": [{"harness": "claude", "account": "a", "cap": 1}], "sessions": {"claude:a": 0}}
    bus = open_bus(BusConfig())
    try:
        slots = account_slots.Slots(cast(Bus, bus), "host", lambda: report)
        assert slots.take("XXXX", "claude", "a") == "a"
        if operation == "take":
            assert slots.take("next", "claude", "a") is None
        elif operation == "launch":
            invoke = Mock()
            with pytest.raises(account_slots.Unavailable, match="No account slot available"):
                slots.launch("next", "claude", "a", invoke)
            invoke.assert_not_called()
        else:
            assert slots.take("next", "claude", "a", previous="XXXX") == "a"
            slots.release("next", "claude", "a")
            entry = bus.state("account-slots").get(account_slots.key("claude", "a"))
            assert entry is not None
            assert json.loads(entry.value)["holders"] == {}
    finally:
        bus.close()


@pytest.mark.feature("successor-launch-holds-agent-caps")
def test_a_zero_session_cap_refuses_even_an_observed_predecessor() -> None:
    report = {
        "slots": [{"harness": "claude", "account": "a", "cap": 0}],
        "sessions": {"claude:a": 0, "_executions": {"claude:a": ["old"]}},
    }
    bus = open_bus(BusConfig())
    try:
        slots = account_slots.Slots(cast(Bus, bus), "host", lambda: report)
        assert slots.take("next", "claude", "a", previous="old") is None
    finally:
        bus.close()


@pytest.mark.feature("successor-launch-holds-agent-caps")
def test_account_ceiling_handles_an_empty_harness_and_names_a_full_one(monkeypatch: pytest.MonkeyPatch) -> None:
    from hooks.context import account_sessions

    monkeypatch.setattr(guard, "sessions", lambda: [])
    monkeypatch.setattr(account_sessions, "local_processes", lambda: {})
    env = {guard.MARK: "1", "AGENTIHOOKS_HIVE_SESSION_CEILING": "1"}
    guard.check_account("codex", "a", env)
    monkeypatch.setattr(account_sessions, "local_processes", lambda: {"codex": {7: "a"}})
    with pytest.raises(RuntimeError, match="^session ceiling cap: 1 of 1 agents$"):
        guard.check_account("codex", "a", env)


@pytest.mark.feature("successor-launch-holds-agent-caps")
def test_observed_predecessor_credit_cannot_bypass_an_existing_account_master() -> None:
    report = {
        "slots": [{"harness": "claude", "account": "a", "cap": 1}],
        "sessions": {"claude:a": 0, "_executions": {"claude:a": ["live-old"]}},
    }
    bus = open_bus(BusConfig())
    try:
        slots = account_slots.Slots(cast(Bus, bus), "host", lambda: report)
        assert slots.take("resident-master", "claude", "a", master=True) == "a"
        assert slots.take("next-master", "claude", "a", master=True, previous="live-old") is None
        entry = bus.state("account-slots").get(account_slots.key("claude", "a"))
        assert entry is not None
        assert set(json.loads(entry.value)["holders"]) == {"resident-master"}
    finally:
        bus.close()
