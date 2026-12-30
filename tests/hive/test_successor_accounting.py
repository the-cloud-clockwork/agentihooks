import subprocess
import sys
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock

import pytest

from scripts import launch_admission as guard
from scripts.swarm import local_slots
from scripts.swarm.store import AgentRecord
from tests.hive.test_controller_launch import setup as setup
from tests.store_double import StoreDouble


@pytest.mark.feature("successor-launch-holds-agent-caps")
@pytest.mark.parametrize("lane", ["eng", "ci", "plan", "review"])
def test_live_successors_in_every_worker_lane_are_counted_once(monkeypatch: pytest.MonkeyPatch, lane: str) -> None:
    store = Mock()
    store.redis = StoreDouble()
    store.key.side_effect = lambda slug, name: f"{slug}:{name}"
    known = AgentRecord("known", "eng", "task")
    store.slugs.return_value = ["mine"]
    store.agents.return_value = [
        known,
        AgentRecord("finished", lane, "task", state="finished"),
        AgentRecord("ended", lane, "task", state="ended"),
    ]
    live = [
        SimpleNamespace(name="known", target="claude", process=SimpleNamespace(pid=1)),
        SimpleNamespace(name="new", target="codex", process=SimpleNamespace(pid=2)),
        SimpleNamespace(name="new", target="codex", process=SimpleNamespace(pid=2)),
    ]
    read = Mock(return_value=("mine", lane))
    monkeypatch.setattr(guard, "agent_environ", read)
    monkeypatch.setattr(guard, "hive_id", lambda: "host")
    records = guard._records(store, cast(Any, live))
    assert len(records) == 2
    assert records[0] == ("mine", known)
    assert records[1][0] == "mine"
    assert records[1][1].name == "new"
    assert records[1][1].lane == lane
    assert records[1][1].hive == "host"
    read.assert_called_once_with(2, (guard.SWARM, guard.LANE))
    store.config.return_value = SimpleNamespace(**{f"max_{lane}": 1}, max_agents=1)
    with pytest.raises(RuntimeError, match=f"{lane} lane cap"):
        guard.require_room(guard._lane_limits(store, guard.Scope("host", "mine", lane, "extra"), records))


@pytest.mark.feature("successor-launch-holds-agent-caps")
@pytest.mark.parametrize("held", [2, 3])
def test_hive_limits_combine_live_and_placed_workers_with_measured_headroom(
    monkeypatch: pytest.MonkeyPatch, held: int
) -> None:
    store = Mock()
    store.config.return_value = SimpleNamespace(local_max_agents=10)
    store.redis.zscore.return_value = None
    monkeypatch.setattr(guard.admission, "pending", lambda *args: 0)
    scope = guard.Scope("host", "mine", "eng", "next", "old")
    records = [
        ("mine", AgentRecord("old", "eng", "task", runtime_target={"host_id": "host"})),
        ("other", AgentRecord("peer", "ci", "task", hive="host")),
        ("mine", AgentRecord("foreign", "eng", "task", hive="elsewhere")),
        ("mine", AgentRecord("master", "master", "", hive="host")),
        ("mine", AgentRecord("slave", "slave", "", hive="host")),
    ]
    previous, measured, top = {"old": "measurement"}, {"current": "measurement"}, object()
    monkeypatch.setattr(local_slots, "occupancy", Mock(return_value=(2, held)))
    monkeypatch.setattr(local_slots, "occupants", Mock(return_value={"old", "peer", "pending"}))
    monkeypatch.setattr(local_slots, "live", lambda: {"old", "live-only", "second-live"})
    show = Mock(return_value={"max_agents": 4})
    clock = Mock(return_value=12345)
    read = Mock(return_value=previous)
    measure = Mock(return_value=measured)
    ceiling = Mock(return_value=top)
    room = Mock(return_value=SimpleNamespace(room=2))
    monkeypatch.setattr(guard.registry, "show", show)
    monkeypatch.setattr(guard.lease, "now_ms", clock)
    monkeypatch.setattr(guard.headroom, "read", read)
    monkeypatch.setattr(guard.headroom, "measure", measure)
    monkeypatch.setattr(guard.ceiling, "ceiling", ceiling)
    monkeypatch.setattr(guard.admission, "room", room)
    limits, maximum = guard._host_limits(store, scope, records)
    assert limits == [
        guard.Limit("local slots", held, 10, 1),
        guard.Limit("hive max agents", 4, 4, 1),
        guard.Limit("hive room", 0, 2, 1),
    ]
    assert maximum == 4
    guard.require_room(limits)
    store.config.assert_called_once_with("mine")
    cast(Mock, local_slots.occupancy).assert_called_once_with(store, "host")
    cast(Mock, local_slots.occupants).assert_called_once_with(store, "host")
    show.assert_called_once_with(store.redis, "host")
    clock.assert_called_once_with(store)
    read.assert_called_once_with(store.redis, "host", 12345)
    measure.assert_called_once_with(12345, previous=previous)
    ceiling.assert_called_once_with(4, measured)
    room.assert_any_call(measured, 2, held - 2, top)
    room.assert_any_call(measured, 2, 0, top)
    assert room.call_count == 2
    room.return_value = SimpleNamespace(room=0, reason="memory", detail="no free memory")
    with pytest.raises(RuntimeError, match="hive room cap: memory: no free memory"):
        guard._host_limits(store, guard.Scope("host", "mine", "eng", "extra"), records)


@pytest.mark.feature("successor-launch-holds-agent-caps")
def test_atomic_claim_settles_expired_host_and_lane_claims_and_credits_the_worker(
    setup: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = local_slots.PENDING_MS + 100
    monkeypatch.setattr(local_slots.lease, "now_ms", lambda store: now)
    monkeypatch.setattr(local_slots, "live", lambda: {"old"})
    host = local_slots.key("workstation")
    lane = setup.store.key(setup.config.slug, "successor-admission:eng")
    setup.store.redis.hset(host, mapping={"mine/expired": 100, "mine/old": now - 1})
    setup.store.redis.hset(lane, mapping={"expired": 100, "old": now - 1})
    budget = local_slots.Budget(lane, "eng lane", 1, frozenset({"old"}))
    request = local_slots.Successor("workstation", setup.config.slug, "next", 1, "old", (budget,))
    assert local_slots.claim_successor(setup.store, request) == 0
    assert setup.store.redis.hgetall(host) == {f"{setup.config.slug}/next": str(now)}
    assert setup.store.redis.hgetall(lane) == {"next": str(now)}
    assert 0 < setup.store.redis.pttl(lane) <= local_slots.PENDING_MS
    with pytest.raises(RuntimeError, match="eng lane cap: 2 of 1 agents"):
        local_slots.claim_successor(
            setup.store,
            local_slots.Successor("workstation", setup.config.slug, "extra", 2, budgets=(budget,)),
        )


@pytest.mark.feature("successor-launch-holds-agent-caps")
@pytest.mark.parametrize("lane", ["master", "slave"])
def test_successor_admission_preserves_non_worker_lane_exemptions(
    setup: Any, monkeypatch: pytest.MonkeyPatch, lane: str
) -> None:
    monkeypatch.setattr(guard, "connect", lambda environ: setup.store)
    monkeypatch.setattr(guard, "sessions", lambda: [])
    monkeypatch.setattr(guard, "hive_id", lambda: "workstation")
    env = {guard.SWARM: setup.config.slug, guard.LANE: lane, guard.SESSION: "not-live"}
    guard.check(env, "successor", "claude", dry_run=True)
    assert setup.store.redis.hgetall(local_slots.key("workstation")) == {}
    assert guard._lane_limits(setup.store, guard.Scope("workstation", setup.config.slug, lane, "next"), []) == []


@pytest.mark.feature("successor-launch-holds-agent-caps")
def test_slave_records_consume_only_total_reservations() -> None:
    store = Mock()
    store.redis = StoreDouble()
    store.config.return_value = SimpleNamespace(max_eng=1, max_agents=1)
    store.key.return_value = "mine:successor-admission"
    records = [("mine", AgentRecord("slave", "slave", ""))]
    scope = guard.Scope("host", "mine", "eng", "next")
    limits = guard._lane_limits(store, scope, records)
    assert limits == [guard.Limit("eng lane", 0, 1), guard.Limit("swarm max agents", 1, 1)]
    with pytest.raises(RuntimeError, match="swarm max agents cap"):
        guard.require_room(limits)
    assert guard._budgets(store, scope, records) == (
        local_slots.Budget("mine:successor-admission:eng", "eng lane", 1, frozenset()),
        local_slots.Budget("mine:successor-admission:total", "swarm max agents", 1, frozenset({"slave"})),
    )


@pytest.mark.feature("successor-launch-holds-agent-caps")
def test_init_agent_import_does_not_require_ledger_serialization_dependencies() -> None:
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            'import sys; sys.modules["orjson"] = None; from scripts import init_agent; assert callable(init_agent.main)',
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.feature("successor-launch-holds-agent-caps")
def test_admission_resolves_the_same_hive_identity_as_first_launch(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm import commands

    monkeypatch.setattr(commands, "hive_id", lambda: "registered-host")
    assert guard.hive_id() == "registered-host"


@pytest.mark.feature("successor-launch-holds-agent-caps")
@pytest.mark.parametrize("machine", ["host", "foreign"])
def test_explicit_runtime_placement_controls_worker_and_host_membership(
    monkeypatch: pytest.MonkeyPatch, machine: str
) -> None:
    from scripts.hive import scope
    from scripts.swarm import commands

    monkeypatch.setattr(commands, "hive_id", lambda: "host")
    monkeypatch.setattr(scope, "member", lambda: "host")
    row = AgentRecord("worker", "eng", "task", runtime_backend="local", runtime_target={"host_id": machine})
    assert local_slots._local_worker(row) == (machine == "host")
    assert guard._host_member(row, "host") == (machine == "host")


@pytest.mark.feature("successor-launch-holds-agent-caps")
def test_occupants_use_the_requested_host_clock_and_unexpired_reservations(
    setup: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = local_slots.PENDING_MS + 1
    clock = Mock(return_value=now)
    monkeypatch.setattr(local_slots.lease, "now_ms", clock)
    monkeypatch.setattr(local_slots, "live", lambda: set())
    setup.store.redis.hset(local_slots.key("host"), mapping={"mine/team/old": now - 1, "mine/expired": 0})
    setup.store.redis.hset(local_slots.key("other"), mapping={"other/foreign": now - 1})
    assert local_slots.occupants(setup.store, "host") == {"team/old"}
    clock.assert_called_once_with(setup.store)
    request = local_slots.Successor("host", "mine", "next", 1, "team/old")
    assert local_slots.claim_successor(setup.store, request, dry_run=True) == 0


@pytest.mark.feature("successor-launch-holds-agent-caps")
def test_a_successor_retries_a_conflicting_transaction_and_watches_all_budgets(
    setup: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.storage.errors import Changed

    monkeypatch.setattr(local_slots, "live", lambda: set())
    clock = Mock(return_value=12345)
    monkeypatch.setattr(local_slots.lease, "now_ms", clock)
    factory = setup.store.redis.pipeline
    watches = []

    def pipeline() -> Any:
        pipe = factory()
        watch = Mock(wraps=pipe.watch)
        pipe.watch = watch
        if not watches:
            watch.side_effect = Changed()
        watches.append(watch)
        return pipe

    monkeypatch.setattr(setup.store.redis, "pipeline", pipeline)
    budget = local_slots.Budget("my-budget", "eng lane", 1, frozenset())
    request = local_slots.Successor("host", "mine", "next", 1, budgets=(budget,))
    assert local_slots.claim_successor(setup.store, request) == 0
    watched = [watch for watch in watches if watch.called]
    assert len(watched) == 2
    for watch in watched:
        from scripts import seat_priority

        watch.assert_called_once_with(local_slots.key("host"), seat_priority.key("slots:host"), "my-budget")
    clock.assert_called_once_with(setup.store)
    assert setup.store.redis.hgetall(local_slots.key("host")) == {"mine/next": "12345"}
    assert setup.store.redis.hgetall("my-budget") == {"next": "12345"}
