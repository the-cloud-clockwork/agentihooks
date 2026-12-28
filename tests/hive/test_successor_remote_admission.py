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
    setup.selected = SimpleNamespace(hive="remote", master_placement=None, first=False)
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
