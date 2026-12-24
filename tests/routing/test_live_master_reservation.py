from dataclasses import replace
from unittest.mock import Mock

import pytest

from scripts.routing import master_account, reservation
from scripts.swarm import store as swarm_store
from scripts.swarm.store import AgentRecord, Unreachable


@pytest.fixture
def fleet(monkeypatch: pytest.MonkeyPatch) -> tuple[Mock, dict[str, list[AgentRecord]]]:
    import fakeredis

    records = {"crew": [], "other": []}
    store = Mock(redis=fakeredis.FakeRedis(decode_responses=True))
    store.slugs.return_value = list(records)
    store.agents.side_effect = records.__getitem__
    monkeypatch.setattr(swarm_store, "connect", Mock(return_value=store))
    monkeypatch.setattr(
        master_account,
        "load_logins",
        Mock(return_value=tuple(master_account.MasterAccount("claude", slug) for slug in ("first", "second", "third"))),
    )
    return store, records


@pytest.mark.feature("worker-live-master-reservation")
def test_only_the_live_master_account_closes_and_the_line_moves(
    fleet: tuple[Mock, dict[str, list[AgentRecord]]],
) -> None:
    _, records = fleet
    master = AgentRecord("master@123456-1", "master", "", seat="master@crew", harness="claude", account="second")
    records["crew"] = [master]
    gate = reservation.slot_gate("claude", {})
    assert gate.accounts == frozenset({"second"})
    assert [gate.closes(slug, 70.0) for slug in ("first", "second", "third")] == [False, True, False]
    assert not gate.closes("second", 70.1)
    records["crew"] = [replace(master, account="third")]
    moved = reservation.slot_gate("claude", {})
    assert moved.accounts == frozenset({"third"})
    assert not moved.closes("second", 70.0)
    assert moved.closes("third", 70.0)


@pytest.mark.feature("worker-live-master-reservation")
def test_live_accounts_across_swarms_and_harnesses_need_no_declared_slot(
    fleet: tuple[Mock, dict[str, list[AgentRecord]]],
) -> None:
    _, records = fleet
    records["crew"] = [
        AgentRecord("master@123456-1", "master", "", seat="master@crew", harness="claude", account="outside_slot")
    ]
    records["other"] = [
        AgentRecord("master@654321-1", "master", "", seat="master@other", harness="codex", account="cx")
    ]
    assert reservation.slot_gate("claude", {}).accounts == frozenset({"outside-slot"})
    assert reservation.slot_gate("codex", {}).accounts == frozenset({"cx"})


@pytest.mark.parametrize(
    "state,kind,expected",
    [
        ("finished", "subscription", frozenset({"first", "second", "third"})),
        ("working", "api", frozenset()),
    ],
)
@pytest.mark.feature("worker-live-master-reservation")
def test_finished_and_api_masters_do_not_reserve_worker_subscriptions(
    fleet: tuple[Mock, dict[str, list[AgentRecord]]], state: str, kind: str, expected: frozenset[str]
) -> None:
    _, records = fleet
    records["crew"] = [
        AgentRecord(
            "master@123456-1",
            "master",
            "",
            seat="master@crew",
            harness="claude",
            account="second",
            state=state,
            route_kind=kind,
        )
    ]
    assert reservation.slot_gate("claude", {}).accounts == expected


@pytest.mark.feature("worker-live-master-reservation")
def test_an_empty_live_census_keeps_every_declared_login_held(
    fleet: tuple[Mock, dict[str, list[AgentRecord]]],
) -> None:
    assert reservation.slot_gate("claude", {}).accounts == frozenset({"first", "second", "third"})


@pytest.mark.parametrize("error", ["os", "connection", "unreachable"])
@pytest.mark.feature("worker-live-master-reservation")
def test_an_unreadable_live_census_keeps_every_declared_login_held(
    fleet: tuple[Mock, dict[str, list[AgentRecord]]], error: str
) -> None:
    from redis.exceptions import ConnectionError

    errors = {"os": OSError, "connection": ConnectionError, "unreachable": Unreachable}
    store, _ = fleet
    store.agents.side_effect = errors[error]("unavailable")
    assert reservation.slot_gate("claude", {}).accounts == frozenset({"first", "second", "third"})


@pytest.mark.feature("worker-live-master-reservation")
def test_a_live_master_without_an_account_keeps_the_wider_hold(
    fleet: tuple[Mock, dict[str, list[AgentRecord]]],
) -> None:
    _, records = fleet
    records["crew"] = [AgentRecord("master@123456-1", "master", "", seat="master@crew", harness="claude")]
    assert reservation.slot_gate("claude", {}).accounts == frozenset({"first", "second", "third"})


@pytest.mark.feature("worker-live-master-reservation")
def test_quota_policy_worker_handoff_follows_the_live_master_account(
    fleet: tuple[Mock, dict[str, list[AgentRecord]]], monkeypatch: pytest.MonkeyPatch
) -> None:
    from hooks.context import account_sessions, quota_policy
    from scripts.quick import member
    from scripts.swarm_v2 import quota

    _, records = fleet
    master = AgentRecord("master@123456-1", "master", "", seat="master@crew", harness="claude", account="second")
    records["crew"] = [master]
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", "engineer@123456-2")
    monkeypatch.setenv("AGENTIHOOKS_TARGET", "claude")
    monkeypatch.delenv("AH_ROUTE_API", raising=False)
    monkeypatch.setattr(member, "explicit_authentication", lambda session_id, environ: False)
    monkeypatch.setattr(quota_policy, "_session_windows", lambda session_id: (10.0, 30.0, None, None))
    monkeypatch.setattr(account_sessions, "agent_pid", lambda: 1)
    monkeypatch.setattr(account_sessions, "session_account", lambda pid: "first")
    monkeypatch.setattr(account_sessions, "sessions_by_account", lambda **kwargs: {})
    monkeypatch.setattr(quota, "fleet_observations", lambda environ: {})
    spare = quota_policy.Candidate("spare", 10.0, 10.0, 0, 0.0, 6)
    monkeypatch.setattr(quota_policy, "_other_accounts", lambda sessions, observed: [spare])
    monkeypatch.setattr(quota_policy, "_api_accounts", lambda sessions: [])
    monkeypatch.setattr(quota_policy, "_login_accounts", lambda environ: [])
    monkeypatch.setattr(quota_policy, "push_active", lambda session_id: False)
    assert quota_policy.evaluate("worker") is None
    records["crew"] = [replace(master, account="first")]
    decision = quota_policy.evaluate("worker")
    assert decision is not None and decision.target is not None
    assert (decision.action, decision.trigger, decision.target.account) == ("handoff", "week", "spare")


@pytest.mark.feature("worker-live-master-reservation")
@pytest.mark.parametrize("state", ["stopped", "paused", "running", "stopping", "drained"])
def test_only_a_stopped_swarms_orphan_master_seat_is_ignored(
    fleet: tuple[Mock, dict[str, list[AgentRecord]]], monkeypatch: pytest.MonkeyPatch, state: str
) -> None:
    from scripts.swarm_v2 import masters

    store, records = fleet
    records["crew"] = [
        AgentRecord("master@123456-1", "master", "", seat="master@crew", harness="claude", account="second")
    ]
    store.config.return_value = swarm_store.SwarmConfig("other", "/repo", 0, 0, state=state)
    original = masters.held
    monkeypatch.setattr(
        masters,
        "held",
        lambda redis, slug, agents: original(redis, slug, agents) if slug == "crew" else {"master@other": "orphan"},
    )
    expected = frozenset({"second"}) if state == "stopped" else frozenset({"first", "second", "third"})
    assert reservation.slot_gate("claude", {}).accounts == expected


@pytest.mark.feature("worker-live-master-reservation")
def test_a_master_with_a_record_still_reserves_its_account_in_a_stopped_swarm(
    fleet: tuple[Mock, dict[str, list[AgentRecord]]],
) -> None:
    store, records = fleet
    records["crew"] = [
        AgentRecord("master@123456-1", "master", "", seat="master@crew", harness="claude", account="second")
    ]
    store.config.return_value = swarm_store.SwarmConfig("crew", "/repo", 0, 0, state="stopped")
    assert reservation.slot_gate("claude", {}).accounts == frozenset({"second"})


@pytest.mark.feature("worker-live-master-reservation")
@pytest.mark.parametrize("failure", ["nats", "runtime", "conflict"])
def test_unreadable_bus_master_state_retains_the_wider_hold(
    fleet: tuple[Mock, dict[str, list[AgentRecord]]], failure: str
) -> None:
    from nats.errors import Error

    from scripts.events import state
    from scripts.events.bus import StateConflict

    store, _ = fleet
    errors = {"nats": Error, "runtime": RuntimeError, "conflict": StateConflict}
    store.agents.side_effect = errors[failure]("unavailable")
    assert reservation.slot_gate("claude", {state.BACKEND_ENV: "bus"}).accounts == frozenset(
        {"first", "second", "third"}
    )


@pytest.mark.feature("worker-live-master-reservation")
def test_a_new_check_looks_up_the_live_masters_again(
    fleet: tuple[Mock, dict[str, list[AgentRecord]]],
) -> None:
    _, records = fleet
    master = AgentRecord("master@123456-1", "master", "", seat="master@crew", harness="claude", account="second")
    records["crew"] = [master]
    with master_account.one_reading():
        assert reservation.slot_gate("claude", {}).accounts == frozenset({"second"})
    records["crew"] = [replace(master, account="third")]
    with master_account.one_reading():
        assert reservation.slot_gate("claude", {}).accounts == frozenset({"third"})
    records["crew"] = [master]
    assert reservation.slot_gate("claude", {}).accounts == frozenset({"second"})


@pytest.mark.feature("worker-live-master-reservation")
def test_a_failed_lookup_is_not_kept_for_the_rest_of_a_check(
    fleet: tuple[Mock, dict[str, list[AgentRecord]]],
) -> None:
    store, records = fleet
    records["crew"] = [
        AgentRecord("master@123456-1", "master", "", seat="master@crew", harness="claude", account="second")
    ]
    with master_account.one_reading():
        store.agents.side_effect = Unreachable("unavailable")
        assert reservation.slot_gate("claude", {}).accounts == frozenset({"first", "second", "third"})
        store.agents.side_effect = records.__getitem__
        assert reservation.slot_gate("claude", {}).accounts == frozenset({"second"})
