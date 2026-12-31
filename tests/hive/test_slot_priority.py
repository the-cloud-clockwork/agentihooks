import json
from collections.abc import Iterator
from dataclasses import replace
from types import SimpleNamespace

import pytest

from scripts import launch_admission, seat_priority
from scripts.hive import admission, registry
from scripts.swarm import local_slots
from scripts.swarm.store import AgentRecord
from tests.hive.test_controller_launch import setup as setup


@pytest.mark.parametrize("higher", ["master", "slave", "expert"])
@pytest.mark.feature("seat-priority-slot-order")
def test_a_local_claim_cannot_take_a_waiting_higher_class_slot(
    setup: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, higher: str
) -> None:
    monkeypatch.setattr(local_slots, "live", lambda: set())
    slug = setup.config.slug
    seat_priority.remember(setup.store.redis, "slots:host", seat_priority.Request("first", higher), "no slot")
    request = seat_priority.Request(f"{slug}/next", "eng", owner=f"{slug}/task")

    blocked = higher != "expert"
    assert local_slots.claim(setup.store, "host", slug, "task", request, 1) == int(blocked)
    assert set(setup.store.redis.hgetall(local_slots.key("host"))) == (set() if blocked else {request.member})


@pytest.mark.feature("seat-priority-slot-order")
def test_a_local_claim_uses_its_actual_profile_and_keeps_its_own_credit(
    setup: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(local_slots, "live", lambda: set())
    slug = setup.config.slug
    seat_priority.remember(setup.store.redis, "slots:host", seat_priority.Request("worker", "eng"), "no slot")
    request = seat_priority.Request(f"{slug}/next", "review", "expert", owner=f"{slug}/task")

    assert local_slots.claim(setup.store, "host", slug, "task", request, 1) == 0
    assert local_slots.claim(setup.store, "host", slug, "task", request, 1) == 0
    assert set(setup.store.redis.hgetall(local_slots.key("host"))) == {request.member}


@pytest.mark.feature("seat-priority-slot-order")
def test_a_wait_on_another_host_does_not_consume_a_local_slot(
    setup: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(local_slots, "live", lambda: set())
    slug = setup.config.slug
    seat_priority.remember(setup.store.redis, "slots:other", seat_priority.Request("first", "expert"), "no slot")
    assert local_slots.claim(setup.store, "host", slug, "task", "next", 1) == 0
    assert set(setup.store.redis.hgetall(local_slots.key("host"))) == {f"{slug}/next"}


@pytest.mark.parametrize("dry_run", [False, True])
@pytest.mark.feature("seat-priority-slot-order")
def test_a_worker_successor_cannot_take_a_waiting_expert_slot_or_change_receipts(
    setup: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, dry_run: bool
) -> None:
    monkeypatch.setattr(local_slots, "live", lambda: set())
    slug = setup.config.slug
    seat_priority.remember(setup.store.redis, "slots:host", seat_priority.Request("first", "master"), "no slot")
    identity = seat_priority.Request(f"{slug}/next", "eng", owner=f"{slug}/task")
    request = local_slots.Successor("host", slug, "next", 1, priority=identity)
    before = setup.store.redis.hgetall(seat_priority.key("slots:host"))

    assert local_slots.claim_successor(setup.store, request, dry_run=dry_run) == 1
    assert request.receipts == {}
    assert setup.store.redis.hgetall(local_slots.key("host")) == {}
    if dry_run:
        assert setup.store.redis.hgetall(seat_priority.key("slots:host")) == before


@pytest.mark.feature("seat-priority-slot-order")
def test_a_successor_keeps_its_predecessor_when_a_higher_class_waits(setup: SimpleNamespace) -> None:
    assert admission.reserve(setup.store.redis, "host", "old", 1)[0]
    previous = setup.store.redis.zscore(admission.key("host"), "old")
    seat_priority.remember(setup.store.redis, "hive:host", seat_priority.Request("first", "master"), "no place")
    request = seat_priority.Request("next", "eng")

    assert admission.reserve_successor(setup.store.redis, "host", request, 1, "old") is None
    assert setup.store.redis.zscore(admission.key("host"), "old") == previous
    assert admission.pending(setup.store.redis, "host") == 1


@pytest.mark.feature("seat-priority-slot-order")
def test_retrying_a_successor_reservation_never_counts_its_own_place(setup: SimpleNamespace) -> None:
    first = admission.reserve_successor(setup.store.redis, "host", "next", 1)
    assert first is not None
    retried = admission.reserve_successor(setup.store.redis, "host", "next", 1)
    assert retried is not None
    admission.restore(setup.store.redis, retried)
    assert setup.store.redis.zscore(admission.key("host"), "next") == first.expires


@pytest.mark.feature("seat-priority-slot-order")
def test_a_successor_reservation_preserves_named_hive_affinity(setup: SimpleNamespace) -> None:
    request = seat_priority.Request("next", "expert", hive="home")
    assert admission.reserve_successor(setup.store.redis, "other", request, 1) is None
    assert admission.pending(setup.store.redis, "other") == 0
    assert setup.store.redis.hgetall(seat_priority.key("hive:other")) == {}


@pytest.mark.feature("seat-priority-slot-order")
def test_successful_native_completion_clears_only_its_logical_priority_waits(setup: SimpleNamespace) -> None:
    slug = setup.config.slug
    identity = seat_priority.Request(f"{slug}/next", "expert", owner=f"{slug}/task")
    request = local_slots.Successor("host", slug, "next", 1, priority=identity)
    other = replace(identity, member="other", owner="other")
    for resource in ("slots:host", "hive:host"):
        seat_priority.remember(setup.store.redis, resource, identity, "no place")
        seat_priority.remember(setup.store.redis, resource, other, "no place")
    launch_admission.CURRENT.set((setup.store, request))

    launch_admission.finish(True)

    for resource in ("slots:host", "hive:host"):
        assert set(setup.store.redis.hgetall(seat_priority.key(resource))) == {"other"}


@pytest.fixture
def native_root(setup: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> Iterator[SimpleNamespace]:
    from scripts.hive import headroom
    from scripts.swarm import commands, lease
    from tests.hive.test_controller_launch import write_hive

    write_hive(setup, id="root", ui="yes", excluded=[], max_agents=2)
    setup.reading = {
        "cpus": 1000,
        "load5": 0,
        "total_mb": 1000000,
        "available_mb": 1000000,
        "sessions": {"claude": []},
        "measured_at": lease.now_ms(setup.store),
    }
    setup.store.redis.set(headroom.key("root"), json.dumps(setup.reading))
    monkeypatch.setattr(launch_admission, "connect", lambda environ: setup.store)
    monkeypatch.setattr(launch_admission, "sessions", lambda: [])
    monkeypatch.setattr(launch_admission, "hive_id", lambda: "root")
    monkeypatch.setattr(commands, "hive_id", lambda: "root")
    monkeypatch.setattr(local_slots, "live", set)
    monkeypatch.setattr(headroom, "measure", lambda *args, **kwargs: setup.reading)
    setup.environ = {
        launch_admission.SWARM: setup.config.slug,
        launch_admission.SESSION: "not-live",
        launch_admission.LANE: "master",
        "AGENTIHOOKS_PROFILE": "master",
    }
    yield setup
    launch_admission.finish(False)


def native_record(rig: SimpleNamespace, lane: str, task: str = "") -> AgentRecord:
    name = rig.store.next_name(rig.config.slug, lane)
    label = "eng-1" if lane == "eng" else lane
    return rig.store.start_execution(
        rig.config.slug,
        AgentRecord(name, lane, task, hive="root", harness="claude", seat=f"{label}@{rig.config.slug}"),
    )


@pytest.mark.feature("seat-priority-slot-order")
def test_a_native_master_counts_every_class_once_under_the_physical_hive_cap(native_root: SimpleNamespace) -> None:
    agents = [native_record(native_root, lane) for lane in ("master", "slave")]
    native_root.reading["sessions"]["claude"] = [agent.name for agent in agents]
    with pytest.raises(RuntimeError, match="hive"):
        launch_admission.check(native_root.environ, "next-master", "claude")
    assert admission.pending(native_root.store.redis, "root") == 0
    assert launch_admission.MARK not in native_root.environ


@pytest.mark.parametrize("resource", ["hive:root", "slots:root"])
@pytest.mark.parametrize("higher", ["master", "expert"])
@pytest.mark.feature("seat-priority-slot-order")
def test_a_native_slave_cannot_pass_a_waiting_higher_class(
    native_root: SimpleNamespace, resource: str, higher: str
) -> None:
    registry.update(native_root.store.redis, "root", ["max-agents=1"])
    seat_priority.remember(native_root.store.redis, resource, seat_priority.Request("first", higher), "no place")
    before = native_root.store.redis.hgetall(seat_priority.key(resource))
    native_root.environ.update({launch_admission.LANE: "slave", "AGENTIHOOKS_PROFILE": "slave"})
    if higher == "expert":
        assert launch_admission.check(native_root.environ, "next-slave", "claude", dry_run=True)
    else:
        with pytest.raises(RuntimeError, match=higher):
            launch_admission.check(native_root.environ, "next-slave", "claude", dry_run=True)
    assert native_root.store.redis.hgetall(seat_priority.key(resource)) == before
    assert admission.pending(native_root.store.redis, "root") == 0
    assert native_root.store.redis.hgetall(local_slots.key("root")) == {}


@pytest.mark.feature("seat-priority-slot-order")
def test_the_native_root_slave_exception_counts_its_place_and_holds_the_next_worker(
    native_root: SimpleNamespace,
) -> None:
    native_root.reading["sessions"]["claude"] = ["master-one", "master-two"]
    native_root.environ.update({launch_admission.LANE: "slave", "AGENTIHOOKS_PROFILE": "slave"})
    assert launch_admission.check(native_root.environ, "next-slave", "claude")
    assert admission.pending(native_root.store.redis, "root") == 1
    worker = {
        launch_admission.SWARM: native_root.config.slug,
        launch_admission.SESSION: "not-live",
        launch_admission.LANE: "eng",
        "AGENTIHOOKS_PROFILE": "engineer",
    }
    with pytest.raises(RuntimeError, match="hive"):
        launch_admission.check(worker, "next-worker", "claude")


@pytest.mark.feature("seat-priority-slot-order")
def test_a_native_master_and_remote_launch_share_the_last_physical_place(native_root: SimpleNamespace) -> None:
    from scripts.hive import registry

    native_root.store.redis.hset(registry.key("root"), "max_agents", "1")
    assert launch_admission.check(native_root.environ, "next-master", "claude")
    assert admission.pending(native_root.store.redis, "root") == 1
    selected = SimpleNamespace(hive="root", master_placement=None, first=False)
    worker = SimpleNamespace(name="next-worker", lane="eng", task={"id": "next-worker"})
    assert native_root.launcher.reserve_room(worker, selected)
    assert admission.pending(native_root.store.redis, "root") == 1
    launch_admission.finish(False)
    assert admission.pending(native_root.store.redis, "root") == 0


@pytest.mark.feature("seat-priority-slot-order")
def test_a_reported_native_execution_is_not_counted_again_as_a_pending_place(native_root: SimpleNamespace) -> None:
    agent = native_record(native_root, "master")
    native_root.reading["sessions"]["claude"] = [agent.name]
    member = f"{native_root.config.slug}/{agent.name}/native-execution"
    held = admission.reserve_successor(native_root.store.redis, "root", seat_priority.Request(member, "master"), 2)
    assert held is not None
    selected = SimpleNamespace(hive="root", master_placement=None, first=False)
    worker = SimpleNamespace(name="next-worker", lane="eng", task={"id": "next-worker"})
    assert native_root.launcher.reserve_room(worker, selected) == ""
    assert admission.pending(native_root.store.redis, "root") == 2


@pytest.mark.parametrize("lane", ["master", "slave"])
@pytest.mark.feature("seat-priority-slot-order")
def test_native_critical_lanes_keep_worker_and_global_exemptions_when_the_hive_has_room(
    native_root: SimpleNamespace, lane: str
) -> None:
    native_root.store.redis.hset(
        native_root.store.key(native_root.config.slug, "config"),
        mapping={"local_max_agents": "1", "max_agents": "1"},
    )
    agent = native_record(native_root, "eng", "task")
    native_root.reading["sessions"]["claude"] = [agent.name]
    native_root.environ.update({launch_admission.LANE: lane, "AGENTIHOOKS_PROFILE": lane})
    assert launch_admission.check(native_root.environ, "next", "claude", dry_run=True)
    assert admission.pending(native_root.store.redis, "root") == 0
    assert native_root.store.redis.hgetall(local_slots.key("root")) == {}
    assert launch_admission.MARK not in native_root.environ


@pytest.mark.feature("seat-priority-slot-order")
def test_a_native_master_replaces_its_own_live_place_at_the_cap(
    native_root: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.hive import registry

    native_root.store.redis.hset(registry.key("root"), "max_agents", "1")
    agent = native_record(native_root, "master")
    native_root.reading["sessions"]["claude"] = [agent.name]
    old = SimpleNamespace(session_id="old-session", name=agent.name, target="claude", process=SimpleNamespace(pid=7))
    monkeypatch.setattr(launch_admission, "sessions", lambda: [old])
    monkeypatch.setattr(launch_admission, "agent_environ", lambda *args: ("root", agent.execution_id))
    native_root.environ[launch_admission.SESSION] = "old-session"
    assert launch_admission.check(native_root.environ, "next-master", "claude")
    assert admission.pending(native_root.store.redis, "root") == 1
    assert [row.name for row in native_root.store.agents(native_root.config.slug)] == [agent.name]
