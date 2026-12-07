import json
from contextlib import nullcontext
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.swarm import launch_check, lease, master_start, master_tick_launch, tick_master
from scripts.swarm.store import MASTER, RedisStore
from tests.swarm.test_master_start import StartupRuntime
from tests.swarm.test_tick import store, tasks  # noqa: F401

MASTER_TICK_SPAWN = True


@pytest.fixture
def dispatched(store: RedisStore, monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> Any:  # noqa: F811
    calls: list[tuple[list[str], dict[str, Any]]] = []

    def spawn(argv: list[str], **kwargs: Any) -> SimpleNamespace:
        calls.append((argv, kwargs))
        return SimpleNamespace(pid=4321)

    monkeypatch.setattr(master_tick_launch, "SWARM_HOME", tmp_path)
    monkeypatch.setattr(master_tick_launch.subprocess, "Popen", spawn)
    held = lease.Lease("host", 7, 999999)
    runtime = StartupRuntime()
    runtime.held = held
    actions = master_tick_launch.start("sw", store.config("sw"), store, runtime, 1)
    reservation = store.redis.get(master_tick_launch.key(store, "sw"))
    return SimpleNamespace(
        store=store,
        runtime=runtime,
        held=held,
        calls=calls,
        actions=actions,
        reservation=reservation,
        token=json.loads(reservation)["token"],
    )


@pytest.mark.feature("tick-master-launch-detached")
def test_dispatch_is_reserved_before_the_child_starts_and_another_pass_does_not_duplicate_it(dispatched: Any) -> None:
    assert dispatched.actions == ["started detached master launch 4321"]
    assert len(dispatched.calls) == 1
    argv, options = dispatched.calls[0]
    assert argv[1:4] == ["-P", "-m", master_tick_launch.MODULE]
    assert argv[4:] == ["sw", dispatched.token]
    assert options["start_new_session"] is True
    assert options["stdin"] == master_tick_launch.subprocess.DEVNULL
    assert options["stderr"] == master_tick_launch.subprocess.STDOUT
    assert options["env"]["PATH"]
    assert (
        0
        < dispatched.store.redis.pttl(master_tick_launch.key(dispatched.store, "sw"))
        <= master_tick_launch.LIFETIME_MS
    )
    assert master_tick_launch.start("sw", dispatched.store.config("sw"), dispatched.store, dispatched.runtime, 2) == []
    assert len(dispatched.calls) == 1


@pytest.mark.feature("tick-master-launch-detached")
def test_a_forced_outage_recognizes_dispatch_before_the_child_writes_its_start_record(dispatched: Any) -> None:
    assert not master_start.read(dispatched.store, "sw")
    assert tick_master._starting(dispatched.store, "sw")
    state = tick_master._forced(dispatched.store, "sw", {"since": 1}, 300001, dispatched.actions)
    assert state == {"since": 1, "started_at": 300001, "forced_at": 300001}
    dispatched.store.redis.delete(master_tick_launch.key(dispatched.store, "sw"))
    assert not tick_master._starting(dispatched.store, "sw")


@pytest.mark.feature("tick-master-launch-detached")
def test_a_failed_process_dispatch_releases_its_reservation(store: RedisStore, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    def fail(*args: Any, **kwargs: Any) -> None:
        raise OSError("no process")

    monkeypatch.setattr(master_tick_launch.subprocess, "Popen", fail)
    with pytest.raises(OSError, match="no process"):
        master_tick_launch.start("sw", store.config("sw"), store, StartupRuntime(), 1)
    assert not master_tick_launch.pending(store, "sw")


@pytest.mark.feature("tick-master-launch-detached")
def test_a_late_child_cannot_release_another_dispatch_reservation(dispatched: Any) -> None:
    master_tick_launch.release(dispatched.store, "sw", "different owner")
    assert dispatched.store.redis.get(master_tick_launch.key(dispatched.store, "sw")) == dispatched.reservation
    assert master_tick_launch.run(dispatched.store, "sw", "different token") == []
    assert master_tick_launch.pending(dispatched.store, "sw")


@pytest.mark.feature("tick-master-launch-detached")
def test_a_child_with_an_old_controller_epoch_reports_its_refusal_on_the_next_pass(
    dispatched: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(lease, "current", lambda *args: lease.Lease("other", 8, 999999))
    actions = master_tick_launch.run(dispatched.store, "sw", dispatched.token)
    assert actions == ["master launch refused: the controller lease changed before dispatch"]
    assert not master_tick_launch.pending(dispatched.store, "sw")
    assert (
        master_tick_launch.start("sw", dispatched.store.config("sw"), dispatched.store, dispatched.runtime, 2)
        == actions
    )
    assert len(dispatched.calls) == 1


@pytest.mark.feature("tick-master-launch-detached")
def test_the_child_keeps_the_original_start_record_and_launch_check_for_the_next_pass(
    dispatched: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.swarm import controller
    from scripts.swarm_v2.runtime import routed

    monkeypatch.setattr(lease, "current", lambda *args: dispatched.held)
    monkeypatch.setattr(lease, "held_pass", lambda *args: nullcontext())
    monkeypatch.setattr(lease, "now_ms", lambda *args: 1)
    monkeypatch.setattr(master_tick_launch, "HerdrRuntime", lambda: dispatched.runtime)
    monkeypatch.setattr(master_tick_launch, "deferring", lambda runtime: runtime)
    monkeypatch.setattr(routed, "routed", lambda **kwargs: dispatched.runtime)
    monkeypatch.setattr(controller, "FencedRuntime", lambda *args: dispatched.runtime)
    dispatched.store.put_handoff("sw", MASTER, "original handoff")
    actions = master_tick_launch.run(dispatched.store, "sw", dispatched.token)
    assert actions[0].startswith("spawned master ")
    pending = master_start.read(dispatched.store, "sw")
    assert pending["task"]["handoff"] == "original handoff"
    assert pending["name"] in launch_check.pending(dispatched.store, "sw")
    assert not master_tick_launch.pending(dispatched.store, "sw")
    assert (
        master_tick_launch.start("sw", dispatched.store.config("sw"), dispatched.store, dispatched.runtime, 2)
        == actions
    )
    assert master_tick_launch.start("sw", dispatched.store.config("sw"), dispatched.store, dispatched.runtime, 3) == []
    dispatched.runtime.registered.add(pending["name"])
    assert (
        master_start.observe("sw", dispatched.store.config("sw"), dispatched.store, tasks(), dispatched.runtime, 4)
        == []
    )
    assert not master_start.read(dispatched.store, "sw")
    assert dispatched.store.handoff("sw", MASTER) == ""
    assert len(dispatched.calls) == 1
