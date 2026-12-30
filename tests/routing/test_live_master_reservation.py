import os
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

import pytest

from scripts.routing import master_account, reservation
from scripts.swarm import store as swarm_store
from scripts.swarm.store import AgentRecord, Unreachable


@pytest.fixture
def fleet(monkeypatch: pytest.MonkeyPatch) -> tuple[Mock, dict[str, list[AgentRecord]]]:
    from scripts.swarm_v2 import masters
    from tests.store_double import StoreDouble

    records = {"crew": [], "other": []}
    store = Mock(redis=StoreDouble())
    store.slugs.return_value = list(records)
    store.agents.side_effect = records.__getitem__
    monkeypatch.setattr(masters, "seat_holders", lambda opened, slug: opened.agents(slug))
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
    from scripts.storage.errors import StoreGone

    errors = {"os": OSError, "connection": StoreGone, "unreachable": Unreachable}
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
    monkeypatch.setattr(quota_policy, "_session_windows", lambda session_id: (30.0, None))
    monkeypatch.setattr(account_sessions, "agent_pid", lambda: 1)
    monkeypatch.setattr(account_sessions, "session_account", lambda pid: "first")
    monkeypatch.setattr(account_sessions, "sessions_by_account", lambda **kwargs: {})
    monkeypatch.setattr(quota, "fleet_observations", lambda environ: {})
    spare = quota_policy.Candidate("spare", 10.0, 0, 0.0, 6)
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


class Clock:
    now = 1_800_000_000.0

    def time(self) -> float:
        return self.now


class Seat:
    """A worker on the login ``first`` with 70 percent of its week left, whose hook looks up the live masters."""

    def __init__(self, store: Mock, records: dict[str, list[AgentRecord]], clock: Clock) -> None:
        self.store, self.records, self.clock = store, records, clock

    def master_on(self, account: str) -> None:
        self.store.agents.side_effect = self.records.__getitem__
        self.records["crew"] = [
            AgentRecord("master@123456-1", "master", "", seat="master@crew", harness="claude", account=account)
        ]

    def silent(self) -> None:
        self.store.agents.side_effect = Unreachable("nats did not answer")

    def ordered(self, after: float = 0.0, session: str = "worker") -> bool:
        """Whether a tool call ``after`` seconds later gets the order to hand off."""
        from hooks.context import quota_policy

        self.clock.now += after
        decision = quota_policy.evaluate(session)
        return decision is not None and decision.action == "handoff"


@pytest.fixture
def seat(fleet: tuple[Mock, dict[str, list[AgentRecord]]], monkeypatch: pytest.MonkeyPatch) -> Seat:
    from hooks.context import account_sessions, quota_policy
    from scripts.quick import member
    from scripts.swarm_v2 import quota

    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", "engineer@123456-2")
    monkeypatch.setenv("AGENTIHOOKS_TARGET", "claude")
    monkeypatch.delenv("AH_ROUTE_API", raising=False)
    monkeypatch.setattr(member, "explicit_authentication", lambda session_id, environ: False)
    monkeypatch.setattr(quota_policy, "_session_windows", lambda session_id: (30.0, None))
    monkeypatch.setattr(account_sessions, "agent_pid", lambda: 1)
    monkeypatch.setattr(account_sessions, "session_account", lambda pid: "first")
    monkeypatch.setattr(account_sessions, "sessions_by_account", lambda **kwargs: {})
    monkeypatch.setattr(quota, "fleet_observations", lambda environ: {})
    targets = [
        quota_policy.Candidate("third", 30.0, 0, 0.0, 6),
        quota_policy.Candidate("spare", 35.0, 0, 0.0, 6),
    ]
    monkeypatch.setattr(quota_policy, "_other_accounts", lambda sessions, observed: targets)
    monkeypatch.setattr(quota_policy, "_api_accounts", lambda sessions: [])
    monkeypatch.setattr(quota_policy, "_login_accounts", lambda environ: [])
    monkeypatch.setattr(quota_policy, "push_active", lambda session_id: False)
    clock = Clock()
    monkeypatch.setattr(quota_policy, "time", clock)
    return Seat(*fleet, clock)


@pytest.mark.feature("worker-keeps-its-seat-on-a-late-look-up")
@pytest.mark.parametrize("answered_first", [True, False])
def test_one_failed_look_up_orders_no_worker_away(seat: Seat, answered_first: bool) -> None:
    seat.master_on("second")
    if answered_first:
        assert not seat.ordered()
    seat.silent()
    assert not seat.ordered(after=1)
    assert not seat.ordered(after=118)


@pytest.mark.feature("worker-keeps-its-seat-on-a-late-look-up")
@pytest.mark.parametrize("answered_first", [True, False])
def test_two_minutes_without_an_answer_order_a_worker_away(seat: Seat, answered_first: bool) -> None:
    seat.master_on("second")
    if answered_first:
        assert not seat.ordered()
    seat.silent()
    assert not seat.ordered()
    assert seat.ordered(after=120)
    assert seat.ordered(after=600)


@pytest.mark.feature("worker-goes-on-with-its-hosts-answer")
def test_a_fresh_answer_of_a_neighbour_keeps_a_worker_through_two_failed_look_ups(seat: Seat) -> None:
    seat.silent()
    assert not seat.ordered()
    seat.master_on("second")
    assert not seat.ordered(after=150, session="neighbour")
    seat.silent()
    assert not seat.ordered(after=24)
    assert not seat.ordered(after=95)
    assert seat.ordered(after=2)


@pytest.mark.feature("worker-goes-on-with-its-hosts-answer")
@pytest.mark.parametrize("neighbour_asks", [True, False])
def test_two_failed_look_ups_order_a_worker_away_when_nobody_on_its_host_had_an_answer(
    seat: Seat, neighbour_asks: bool
) -> None:
    seat.silent()
    assert not seat.ordered()
    if neighbour_asks:
        assert not seat.ordered(after=150, session="neighbour")
    assert seat.ordered(after=24 if neighbour_asks else 174)


@pytest.mark.feature("worker-goes-on-with-its-hosts-answer")
def test_a_neighbours_answer_that_names_the_workers_account_orders_it_away_at_once(
    seat: Seat, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hooks.context import quota_policy

    seat.master_on("second")
    assert not seat.ordered()
    seat.master_on("first")
    assert seat.ordered(after=10, session="neighbour")
    seat.silent()
    assert seat.ordered(after=1)
    monkeypatch.setattr(quota_policy, "_session_windows", lambda session_id: (29.9, None))
    assert not seat.ordered(after=1)


@pytest.mark.feature("worker-goes-on-with-its-hosts-answer")
@pytest.mark.parametrize(("age", "ordered"), [(119, False), (121, True)])
def test_a_neighbours_answer_counts_for_two_minutes(seat: Seat, age: int, ordered: bool) -> None:
    seat.silent()
    assert not seat.ordered()
    seat.master_on("second")
    assert not seat.ordered(after=1, session="neighbour")
    seat.silent()
    assert seat.ordered(after=age) is ordered


@pytest.mark.feature("worker-goes-on-with-its-hosts-answer")
def test_each_failed_look_up_of_a_session_leaves_one_log_line(seat: Seat, monkeypatch: pytest.MonkeyPatch) -> None:
    from hooks.context import quota_policy

    lines: list[tuple[str, dict[str, str]]] = []
    monkeypatch.setattr(quota_policy, "log", lambda message, payload: lines.append((message, payload)), raising=False)
    seat.master_on("second")
    assert not seat.ordered()
    assert lines == []
    seat.silent()
    seat.ordered()
    seat.ordered(after=1)
    failed = ("live masters look up failed", {"session_id": "worker", "error": "nats did not answer"})
    assert lines == [failed, failed]


@pytest.mark.feature("worker-keeps-its-seat-on-a-late-look-up")
def test_a_masters_account_orders_a_worker_away_at_once_and_still_after_a_failed_look_up(seat: Seat) -> None:
    seat.master_on("first")
    assert seat.ordered()
    seat.silent()
    assert seat.ordered(after=1)
    assert seat.ordered(after=600)


@pytest.mark.feature("worker-keeps-its-seat-on-a-late-look-up")
def test_the_account_of_a_master_in_slot_two_orders_a_worker_away_at_once(
    seat: Seat, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from hooks.context import account_sessions
    from scripts.routing import place
    from scripts.routing.settings import FileSettings

    monkeypatch.setattr(place, "_client", lambda environ: None)
    monkeypatch.setattr(account_sessions, "session_account", lambda pid: "second")
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    declared = FileSettings(tmp_path / "routing-settings.json")
    declared.set("master-account-claude", "first", "operator", 1.0)
    declared.set("master-account-claude-2", "second", "operator", 1.0)
    assert master_account.load(os.environ)["claude"].slug == "first"
    seat.master_on("second")
    assert seat.ordered()
    seat.silent()
    assert seat.ordered(after=1)


@pytest.mark.feature("worker-keeps-its-seat-on-a-late-look-up")
def test_an_answer_starts_the_two_minutes_again(seat: Seat) -> None:
    seat.silent()
    assert not seat.ordered()
    seat.master_on("second")
    assert not seat.ordered(after=100)
    seat.silent()
    assert not seat.ordered(after=100)
    assert not seat.ordered(after=100)
    assert seat.ordered(after=20)


@pytest.mark.feature("worker-keeps-its-seat-on-a-late-look-up")
def test_each_session_has_its_own_two_minutes(seat: Seat) -> None:
    seat.silent()
    assert not seat.ordered(session="old")
    assert not seat.ordered(after=300, session="new")
    assert seat.ordered(session="old")


@pytest.mark.feature("worker-keeps-its-seat-on-a-late-look-up")
def test_an_account_only_the_last_answer_named_stays_held_through_the_silence(
    seat: Seat, monkeypatch: pytest.MonkeyPatch
) -> None:
    seat.master_on("first")
    assert seat.ordered()
    monkeypatch.setattr(master_account, "load_logins", Mock(side_effect=OSError("settings unreadable")))
    seat.silent()
    assert seat.ordered(after=1)
    assert seat.ordered(after=600)


@pytest.mark.feature("worker-keeps-its-seat-on-a-late-look-up")
def test_a_clock_set_back_holds_every_login(seat: Seat) -> None:
    seat.silent()
    assert not seat.ordered()
    assert seat.ordered(after=-3600)


@pytest.mark.feature("worker-keeps-its-seat-on-a-late-look-up")
def test_a_session_whose_state_cannot_be_kept_holds_every_login(seat: Seat) -> None:
    from hooks import config, state_file

    seat.silent()
    assert seat.ordered(session="")
    config.AGENTIHOOKS_HOME.mkdir(parents=True, exist_ok=True)
    (config.AGENTIHOOKS_HOME / state_file.FOLDER).write_text("a file where the folder belongs")
    assert seat.ordered()


@pytest.mark.feature("worker-keeps-its-seat-on-a-late-look-up")
def test_a_failed_look_up_still_closes_every_login_as_a_handoff_target(
    seat: Seat, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hooks.context import quota_policy

    monkeypatch.setattr(quota_policy, "_session_windows", lambda session_id: (98.0, None))
    seat.master_on("second")
    seat.silent()
    decision = quota_policy.evaluate("worker")
    assert decision is not None and decision.target is not None
    assert decision.target.account == "spare"
    assert {each.account: each.reserved for each in decision.others} == {"third": True, "spare": False}


@pytest.mark.feature("worker-keeps-its-seat-on-a-late-look-up")
def test_a_session_end_forgets_the_last_answer(seat: Seat) -> None:
    from hooks.context import quota_policy

    seat.silent()
    assert not seat.ordered()
    quota_policy.clear_session_state("worker")
    assert not seat.ordered(after=600)


@pytest.mark.feature("worker-keeps-its-seat-on-a-late-look-up")
def test_a_gate_tells_an_answer_from_the_wide_hold(seat: Seat, monkeypatch: pytest.MonkeyPatch) -> None:
    seat.master_on("second")
    assert reservation.slot_gate("claude", {}).answered
    seat.silent()
    assert not reservation.slot_gate("claude", {}).answered
    monkeypatch.setattr(master_account, "load_logins", Mock(side_effect=OSError("settings unreadable")))
    assert reservation.slot_gate("claude", {}) == reservation.SlotGate("claude", frozenset())
    assert not reservation.slot_gate("claude", {}).answered
