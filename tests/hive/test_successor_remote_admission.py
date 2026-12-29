import json
from collections.abc import Iterator
from types import SimpleNamespace

import pytest

from scripts import launch_admission as guard
from scripts.hive import admission, headroom, registry
from scripts.swarm import commands, lease, local_slots
from tests.hive.test_controller_launch import setup as setup


@pytest.fixture
def last_slot(
    setup: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> Iterator[SimpleNamespace]:
    reading = {"cpus": 1000, "load5": 0, "total_mb": 100000, "available_mb": 100000}
    if request.param == admission.CPU:
        reading["cpus"] = 1
    else:
        reading["available_mb"] = 20000 + admission.AGENT_MB
    monkeypatch.setenv(admission.AGENT_CPU_ENV, "0.5")
    assert admission.room(reading).room == 1
    setup.store.redis.hset(
        setup.store.key(setup.config.slug, "config"), mapping={"max_eng": "10", "local_max_agents": "10"}
    )
    setup.store.redis.hset(registry.key("remote"), "max_agents", "10")
    reading["measured_at"] = lease.now_ms(setup.store)
    setup.store.redis.set(headroom.key("remote"), json.dumps(reading))
    monkeypatch.setattr(guard, "connect", lambda environ: setup.store)
    monkeypatch.setattr(guard, "sessions", lambda: [])
    monkeypatch.setattr(guard, "hive_id", lambda: "remote")
    monkeypatch.setattr(commands, "hive_id", lambda: "controller")
    monkeypatch.setattr(local_slots, "live", set)
    monkeypatch.setattr(headroom, "measure", lambda *args, **kwargs: reading)
    setup.environ = {guard.SWARM: setup.config.slug, guard.LANE: "eng", guard.SESSION: "not-live"}
    setup.selected = SimpleNamespace(
        hive="remote", master_placement=None, first=False, profile=SimpleNamespace(profile="engineer")
    )
    yield setup
    guard.finish(False)


@pytest.mark.feature("successor-launch-holds-agent-caps")
@pytest.mark.parametrize("last_slot", [admission.CPU, admission.RAM], indirect=True)
@pytest.mark.parametrize("first", ["ordinary", "successor"])
def test_pending_successor_and_remote_launch_share_the_last_resource_slot(
    last_slot: SimpleNamespace, first: str
) -> None:
    ordinary = SimpleNamespace(name="ordinary", lane="eng", task={"id": "ordinary"})
    if first == "ordinary":
        assert last_slot.launcher.reserve_room(ordinary, last_slot.selected) == ""
        with pytest.raises(RuntimeError, match="hive room cap"):
            guard.check(last_slot.environ, "successor", "claude")
    else:
        assert guard.check(last_slot.environ, "successor", "claude")
        refused = last_slot.launcher.reserve_room(ordinary, last_slot.selected)
        assert "no hive" in refused
    assert admission.pending(last_slot.store.redis, "remote") == 1


@pytest.mark.feature("successor-launch-holds-agent-caps")
@pytest.mark.parametrize("last_slot", [admission.CPU, admission.RAM], indirect=True)
def test_failed_successor_releases_the_shared_room_for_a_remote_launch(last_slot: SimpleNamespace) -> None:
    assert guard.check(last_slot.environ, "successor", "claude")
    guard.finish(False)
    assert admission.pending(last_slot.store.redis, "remote") == 0
    ordinary = SimpleNamespace(name="ordinary", lane="eng", task={"id": "ordinary"})
    assert last_slot.launcher.reserve_room(ordinary, last_slot.selected) == ""
    assert admission.pending(last_slot.store.redis, "remote") == 1


@pytest.mark.feature("successor-launch-holds-agent-caps")
@pytest.mark.parametrize("last_slot", [admission.CPU, admission.RAM], indirect=True)
@pytest.mark.parametrize("same_name", [False, True])
def test_failed_successor_restores_its_pending_predecessor_without_double_counting(
    last_slot: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, same_name: bool
) -> None:
    old = SimpleNamespace(session_id="old-session", name="old", process=SimpleNamespace(pid=7))
    monkeypatch.setattr(guard, "sessions", lambda: [old])
    monkeypatch.setattr(guard, "agent_environ", lambda *args: ("", ""))
    last_slot.environ[guard.SESSION] = old.session_id
    previous = f"{last_slot.config.slug}/old"
    assert admission.reserve(last_slot.store.redis, "remote", previous, 1)[0]
    expires = last_slot.store.redis.zscore(admission.key("remote"), previous)
    last_slot.store.redis.hset(local_slots.key("remote"), previous, lease.now_ms(last_slot.store))
    assert guard.check(last_slot.environ, "old" if same_name else "next", "claude")
    assert admission.pending(last_slot.store.redis, "remote") == 1
    assert last_slot.store.redis.zscore(admission.key("remote"), previous) is None
    guard.finish(False)
    assert last_slot.store.redis.zscore(admission.key("remote"), previous) == expires
    assert admission.pending(last_slot.store.redis, "remote") == 1
    ordinary = SimpleNamespace(name="ordinary", lane="eng", task={"id": "ordinary"})
    assert "no hive" in last_slot.launcher.reserve_room(ordinary, last_slot.selected)


@pytest.mark.feature("successor-launch-holds-agent-caps")
@pytest.mark.parametrize("last_slot", [admission.CPU, admission.RAM], indirect=True)
def test_successor_dry_run_counts_remote_pending_without_reserving(last_slot: SimpleNamespace) -> None:
    assert guard.check(last_slot.environ, "next", "claude", dry_run=True)
    assert admission.pending(last_slot.store.redis, "remote") == 0
    ordinary = SimpleNamespace(name="ordinary", lane="eng", task={"id": "ordinary"})
    assert last_slot.launcher.reserve_room(ordinary, last_slot.selected) == ""
    with pytest.raises(RuntimeError, match="hive room cap"):
        guard.check(last_slot.environ, "next", "claude", dry_run=True)
    assert admission.pending(last_slot.store.redis, "remote") == 1


@pytest.mark.feature("successor-launch-holds-agent-caps")
@pytest.mark.parametrize("last_slot", [admission.CPU, admission.RAM], indirect=True)
def test_a_live_predecessor_can_be_replaced_at_full_resource_capacity(
    last_slot: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    old = SimpleNamespace(session_id="old-session", name="old", process=SimpleNamespace(pid=7))
    monkeypatch.setattr(guard, "sessions", lambda: [old])
    monkeypatch.setattr(guard, "agent_environ", lambda *args: ("", ""))
    monkeypatch.setattr(local_slots, "live", lambda: {"old"})
    reading = {"cpus": 1, "load5": 1, "total_mb": 100000, "available_mb": 20000}
    monkeypatch.setattr(headroom, "measure", lambda *args, **kwargs: reading)
    last_slot.environ[guard.SESSION] = old.session_id
    assert guard.check(last_slot.environ, "next", "claude")
    assert admission.pending(last_slot.store.redis, "remote") == 1
    guard.finish(False)
    assert admission.pending(last_slot.store.redis, "remote") == 0


@pytest.mark.feature("successor-launch-holds-agent-caps")
@pytest.mark.parametrize("last_slot", [admission.CPU, admission.RAM], indirect=True)
def test_a_successful_successor_can_be_replaced_again_before_its_reservation_expires(
    last_slot: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.hive import account_slots

    assert guard.check(last_slot.environ, "next", "claude")
    execution = last_slot.environ[account_slots.EXECUTION_ENV]
    guard.finish(True)
    old = SimpleNamespace(session_id="next-session", name="next", process=SimpleNamespace(pid=7))
    monkeypatch.setattr(guard, "sessions", lambda: [old])
    monkeypatch.setattr(guard, "agent_environ", lambda *args: ("remote", execution))
    monkeypatch.setattr(local_slots, "live", lambda: {"next"})
    reading = {"cpus": 1, "load5": 1, "total_mb": 100000, "available_mb": 20000}
    monkeypatch.setattr(headroom, "measure", lambda *args, **kwargs: reading)
    environ = {guard.SWARM: last_slot.config.slug, guard.LANE: "eng", guard.SESSION: old.session_id}
    assert guard.check(environ, "next", "claude")
    assert admission.pending(last_slot.store.redis, "remote") == 1
    guard.finish(False)
    assert admission.pending(last_slot.store.redis, "remote") == 1
