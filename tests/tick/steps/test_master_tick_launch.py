import json
from contextlib import nullcontext
from importlib import import_module
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.swarm import launch_check, lease, master_start, master_tick_launch, tick_master
from scripts.swarm.store import MASTER, RedisStore
from tests.swarm.test_master_start import StartupRuntime
from tests.swarm.test_tick import store as _store
from tests.swarm.test_tick import tasks

MASTER_TICK_SPAWN = True
store = _store


@pytest.fixture
def dispatched(store: RedisStore, monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> Any:
    calls: list[tuple[list[str], dict[str, Any]]] = []

    def spawn(argv: list[str], **kwargs: Any) -> SimpleNamespace:
        calls.append((argv, kwargs))
        return SimpleNamespace(pid=4321)

    monkeypatch.setattr(master_tick_launch, "SWARM_HOME", tmp_path / "nested" / "swarm-home")
    monkeypatch.setattr(master_tick_launch.master_fallback, "launch_env", lambda environ: {"PATH": "/safe/bin"})
    monkeypatch.setattr(
        master_tick_launch,
        "subprocess",
        SimpleNamespace(
            Popen=spawn,
            DEVNULL=master_tick_launch.subprocess.DEVNULL,
            STDOUT=master_tick_launch.subprocess.STDOUT,
        ),
    )
    held = lease.Lease("host", 7, 999999)
    runtime: Any = StartupRuntime()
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
    assert options["env"] == {"PATH": "/safe/bin"}
    assert options["stdout"].name.endswith("/sw/master-tick-launch.log")
    assert options["stdout"].closed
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
def test_a_failed_process_dispatch_releases_its_reservation(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    monkeypatch.setattr(master_tick_launch, "SWARM_HOME", tmp_path / "nested" / "swarm-home")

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

    routed = import_module("scripts.swarm_v2.runtime.routed")

    deferred, routed_runtime, deployment = object(), object(), object()
    current = Mock(return_value=dispatched.held)
    held_pass = Mock(return_value=nullcontext())
    now_ms = Mock(return_value=1)
    deferring = Mock(return_value=deferred)
    routing = Mock(return_value=routed_runtime)
    fencing = Mock(return_value=dispatched.runtime)
    deployment_for = Mock(return_value=deployment)
    monkeypatch.setattr(lease, "current", current)
    monkeypatch.setattr(lease, "held_pass", held_pass)
    monkeypatch.setattr(lease, "now_ms", now_ms)
    monkeypatch.setattr(master_tick_launch, "HerdrRuntime", lambda: dispatched.runtime)
    monkeypatch.setattr(master_tick_launch, "deferring", deferring)
    monkeypatch.setattr(routed, "routed", routing)
    monkeypatch.setattr(controller, "FencedRuntime", fencing)
    monkeypatch.setattr(controller, "deployment_for", deployment_for)
    spawn = dispatched.runtime.spawn

    def launching(config: Any, lane: str, name: str, task: Any) -> Any:
        record = next(agent for agent in dispatched.store.agents("sw") if agent.name == name)
        assert master_start.deadline_ms(record) >= master_tick_launch.BUDGET.spawn * 1000
        ledger: Any = tasks()
        assert master_start.observe("sw", config, dispatched.store, ledger, dispatched.runtime, 300001) == []
        assert master_start.read(dispatched.store, "sw")["name"] == name
        assert name not in dispatched.runtime.killed
        return spawn(config, lane, name, task)

    dispatched.runtime.spawn = launching
    dispatched.store.put_handoff("sw", MASTER, "original handoff")
    actions = master_tick_launch.run(dispatched.store, "sw", dispatched.token)
    current.assert_called_once_with(dispatched.store, "sw")
    held_pass.assert_called_once_with(dispatched.store, "sw", dispatched.held)
    now_ms.assert_called_once_with(dispatched.store)
    deferring.assert_called_once_with(dispatched.runtime)
    routing.assert_called_once_with(herdr=deferred)
    deployment_for.assert_called_once_with(dispatched.store.config("sw"), master_tick_launch.os.environ)
    fencing.assert_called_once_with(dispatched.store, "sw", dispatched.held, routed_runtime, deployment)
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
    ledger: Any = tasks()
    assert (
        master_start.observe("sw", dispatched.store.config("sw"), dispatched.store, ledger, dispatched.runtime, 4) == []
    )
    assert not master_start.read(dispatched.store, "sw")
    assert dispatched.store.handoff("sw", MASTER) == ""
    assert len(dispatched.calls) == 1


@pytest.mark.feature("tick-master-launch-detached")
def test_dispatch_can_restart_after_release_without_reusing_the_previous_token(dispatched: Any) -> None:
    master_tick_launch.release(dispatched.store, "sw", dispatched.reservation)
    assert master_tick_launch.start("sw", dispatched.store.config("sw"), dispatched.store, dispatched.runtime, 2)
    assert len(dispatched.calls) == 2
    assert dispatched.calls[1][0][-1] != dispatched.token


@pytest.mark.feature("tick-master-launch-detached")
@pytest.mark.parametrize("state", ["stopping", "stopped"])
def test_a_stopping_swarm_does_not_dispatch_a_master(dispatched: Any, state: str) -> None:
    master_tick_launch.release(dispatched.store, "sw", dispatched.reservation)
    assert master_tick_launch.start("sw", SimpleNamespace(state=state), dispatched.store, dispatched.runtime, 2) == []
    assert len(dispatched.calls) == 1


@pytest.mark.feature("tick-master-launch-detached")
def test_pending_startup_keeps_the_next_dispatch_from_starting_another_child(dispatched: Any) -> None:
    master_tick_launch.release(dispatched.store, "sw", dispatched.reservation)
    master_start.begin(dispatched.store, "sw", "pending", {"id": MASTER}, 1)
    assert master_tick_launch.start("sw", dispatched.store.config("sw"), dispatched.store, dispatched.runtime, 2) == []
    assert len(dispatched.calls) == 1


@pytest.mark.feature("tick-master-launch-detached")
def test_a_child_failure_is_reported_by_the_next_pass_and_releases_dispatch(
    dispatched: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    def failure(*args: Any) -> None:
        raise RuntimeError("lease read failed")

    monkeypatch.setattr(lease, "current", failure)
    with pytest.raises(RuntimeError, match="lease read failed"):
        master_tick_launch.run(dispatched.store, "sw", dispatched.token)
    assert not master_tick_launch.pending(dispatched.store, "sw")
    assert master_tick_launch.start("sw", dispatched.store.config("sw"), dispatched.store, dispatched.runtime, 2) == [
        "master launch failed: lease read failed"
    ]
    assert len(dispatched.calls) == 1


@pytest.mark.feature("tick-master-launch-detached")
def test_a_late_child_cannot_publish_its_result_over_a_new_dispatch(
    dispatched: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    def replaced(*args: Any) -> None:
        dispatched.store.redis.set(master_tick_launch.key(dispatched.store, "sw"), "new reservation")
        return None

    monkeypatch.setattr(lease, "current", replaced)
    master_tick_launch.run(dispatched.store, "sw", dispatched.token)
    assert dispatched.store.redis.get(master_tick_launch.key(dispatched.store, "sw")) == "new reservation"
    assert dispatched.store.redis.get(dispatched.store.key("sw", "master-tick-result")) is None


@pytest.mark.feature("tick-master-launch-detached")
def test_the_process_entry_uses_its_swarm_and_dispatch_token(dispatched: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[Any, str, str]] = []
    monkeypatch.setattr(master_tick_launch, "connect", lambda: dispatched.store)
    monkeypatch.setattr(master_tick_launch, "run", lambda *args: calls.append(args))
    assert master_tick_launch.main(["sw", dispatched.token]) == 0
    assert calls == [(dispatched.store, "sw", dispatched.token)]


@pytest.mark.feature("tick-master-launch-detached")
def test_the_child_launches_through_the_launcher_its_caller_hands_it(
    dispatched: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.swarm import controller

    handed = object()
    fencing = Mock(return_value=dispatched.runtime)
    monkeypatch.setattr(lease, "current", lambda *args: dispatched.held)
    monkeypatch.setattr(lease, "held_pass", lambda *args: nullcontext())
    monkeypatch.setattr(master_tick_launch, "HerdrRuntime", Mock(side_effect=AssertionError("the real launcher")))
    monkeypatch.setattr(controller, "FencedRuntime", fencing)
    actions = master_tick_launch.run(dispatched.store, "sw", dispatched.token, lambda: handed)
    assert fencing.call_args.args[3] is handed
    assert actions[0].startswith("spawned master ")
    assert not master_tick_launch.pending(dispatched.store, "sw")


@pytest.mark.feature("tick-master-launch-detached")
def test_dispatch_keys_are_scoped_and_results_expire(dispatched: Any) -> None:
    assert master_tick_launch.key(dispatched.store, "sw") == dispatched.store.key("sw", "master-tick-launch")
    assert master_tick_launch.key(dispatched.store, "other") == dispatched.store.key("other", "master-tick-launch")
    assert not master_tick_launch.pending(dispatched.store, "other")
    master_tick_launch.release(dispatched.store, "sw", dispatched.reservation, ["completed"])
    result_key = dispatched.store.key("sw", "master-tick-result")
    assert json.loads(dispatched.store.redis.get(result_key)) == ["completed"]
    assert 0 < dispatched.store.redis.pttl(result_key) <= master_tick_launch.LIFETIME_MS


@pytest.mark.feature("tick-master-launch-detached")
@pytest.mark.parametrize(
    ("lane", "state", "seat", "starts"),
    [
        (MASTER, "working", "master@sw", False),
        (MASTER, "finished", "master@sw", True),
        ("eng", "working", "eng-1@sw", True),
    ],
)
def test_dispatch_only_waits_for_an_active_lead_master(
    dispatched: Any, monkeypatch: pytest.MonkeyPatch, lane: str, state: str, seat: str, starts: bool
) -> None:
    master_tick_launch.release(dispatched.store, "sw", dispatched.reservation)
    monkeypatch.setattr(dispatched.store, "agents", lambda slug: [SimpleNamespace(lane=lane, state=state, seat=seat)])
    actions = master_tick_launch.start("sw", dispatched.store.config("sw"), dispatched.store, dispatched.runtime, 2)
    assert bool(actions) is starts
    assert len(dispatched.calls) == (2 if starts else 1)
    assert master_tick_launch.pending(dispatched.store, "sw") is starts


@pytest.mark.feature("tick-master-launch-detached")
def test_alerted_startup_retries_only_after_its_retry_window(dispatched: Any) -> None:
    master_tick_launch.release(dispatched.store, "sw", dispatched.reservation)
    master_start.save(dispatched.store, "sw", {"name": "pending", "alerted": True, "at": 100})
    assert (
        master_tick_launch.start(
            "sw", dispatched.store.config("sw"), dispatched.store, dispatched.runtime, 100 + master_start.RETRY_MS - 1
        )
        == []
    )
    assert len(dispatched.calls) == 1
    assert master_tick_launch.start(
        "sw", dispatched.store.config("sw"), dispatched.store, dispatched.runtime, 100 + master_start.RETRY_MS
    ) == ["started detached master launch 4321"]
    assert len(dispatched.calls) == 2


@pytest.mark.feature("tick-master-launch-detached")
@pytest.mark.parametrize("interruption", [KeyboardInterrupt, SystemExit])
def test_an_interrupted_child_releases_dispatch_and_persists_its_empty_result(
    dispatched: Any, monkeypatch: pytest.MonkeyPatch, interruption: type[BaseException]
) -> None:
    monkeypatch.setattr(lease, "current", Mock(side_effect=interruption))
    with pytest.raises(interruption):
        master_tick_launch.run(dispatched.store, "sw", dispatched.token)
    assert not master_tick_launch.pending(dispatched.store, "sw")
    assert dispatched.store.redis.get(dispatched.store.key("sw", "master-tick-result")) == "[]"
