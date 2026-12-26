import json
from contextlib import nullcontext
from importlib import import_module
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.swarm import lease, master_lock, master_tick_launch, revive_smoke
from scripts.swarm import seat_words_smoke as smoke
from scripts.swarm.store import RedisStore
from scripts.tick.steps import masters as master_steps
from tests.swarm.test_master_start import StartupRuntime
from tests.swarm.test_revive_smoke import Scene
from tests.swarm.test_tick import store as _store
from tests.swarm.test_tick import tasks

MASTER_TICK_SPAWN = True
DISPATCHED = ["started detached master launch 4321"]
store = _store


@pytest.fixture
def asking(store: RedisStore, monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> Any:
    calls: list[list[str]] = []

    def spawn(argv: list[str], **kwargs: Any) -> SimpleNamespace:
        calls.append(argv)
        return SimpleNamespace(pid=4321)

    monkeypatch.setattr(master_tick_launch, "SWARM_HOME", tmp_path / "swarm-home")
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
    inline = Mock(return_value=["spawned master in the asking thread"])
    tick: Any = import_module("scripts.swarm.tick")
    monkeypatch.setattr(tick, "_master", inline)
    monkeypatch.setattr(tick, "_recover_master", lambda *args: [])
    runtime: Any = StartupRuntime()
    runtime.held = lease.Lease("host", 7, 999999)
    runtime.deployment = "local"
    return SimpleNamespace(store=store, runtime=runtime, calls=calls, inline=inline)


def reserved(store: RedisStore) -> dict[str, Any]:
    return json.loads(store.redis.get(master_tick_launch.key(store, "sw")))


@pytest.fixture
def child(asking: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    from scripts.swarm import controller

    routing = import_module("scripts.swarm_v2.runtime.routed")
    fenced, routed = object(), object()
    fencing = Mock(return_value=fenced)
    deployment_for = Mock(return_value="hybrid")
    monkeypatch.setattr(lease, "current", lambda *args: asking.runtime.held)
    monkeypatch.setattr(lease, "held_pass", lambda *args: nullcontext())
    monkeypatch.setattr(lease, "now_ms", lambda *args: 5)
    monkeypatch.setattr(master_tick_launch, "HerdrRuntime", lambda: asking.runtime)
    monkeypatch.setattr(master_tick_launch, "deferring", lambda runtime: runtime)
    monkeypatch.setattr(routing, "routed", lambda herdr: routed)
    monkeypatch.setattr(controller, "FencedRuntime", fencing)
    monkeypatch.setattr(controller, "deployment_for", deployment_for)
    return SimpleNamespace(fencing=fencing, deployment_for=deployment_for, fenced=fenced, routed=routed)


@pytest.mark.feature("forced-master-launch-detached")
def test_a_forced_dispatch_keeps_its_force_and_the_deployment_of_the_asking_runtime(asking: Any) -> None:
    actions = master_tick_launch.start("sw", asking.store.config("sw"), asking.store, asking.runtime, 1, forced=True)
    assert actions == DISPATCHED
    kept = reserved(asking.store)
    assert (kept["forced"], kept["deployment"], kept["epoch"]) == (True, "local", 7)
    assert asking.calls[0][4:] == ["sw", kept["token"]]


@pytest.mark.feature("forced-master-launch-detached")
def test_an_unforced_dispatch_reserves_its_token_and_epoch_alone(asking: Any) -> None:
    assert master_tick_launch.start("sw", asking.store.config("sw"), asking.store, asking.runtime, 1) == DISPATCHED
    assert set(reserved(asking.store)) == {"token", "epoch"}


@pytest.mark.feature("forced-master-launch-detached")
def test_a_forced_dispatch_starts_past_a_result_nobody_read_and_leaves_it_to_the_tick(asking: Any) -> None:
    unread = asking.store.key("sw", "master-tick-result")
    asking.store.redis.set(unread, json.dumps(["spawned master of an earlier launch"]))
    actions = master_tick_launch.start("sw", asking.store.config("sw"), asking.store, asking.runtime, 1, forced=True)
    assert actions == DISPATCHED and len(asking.calls) == 1
    assert json.loads(asking.store.redis.get(unread)) == ["spawned master of an earlier launch"]


@pytest.mark.feature("forced-master-launch-detached")
@pytest.mark.parametrize("forced", [True, False])
def test_the_child_launches_with_the_force_and_in_the_deployment_its_dispatch_reserved(
    asking: Any, child: Any, forced: bool
) -> None:
    config = asking.store.config("sw")
    master_tick_launch.start("sw", config, asking.store, asking.runtime, 1, **({"forced": True} if forced else {}))
    actions = master_tick_launch.run(asking.store, "sw", reserved(asking.store)["token"])
    assert actions == ["spawned master in the asking thread"]
    deployment = "local" if forced else "hybrid"
    child.fencing.assert_called_once_with(asking.store, "sw", asking.runtime.held, child.routed, deployment)
    assert child.deployment_for.call_count == (0 if forced else 1)
    launched = asking.inline.call_args
    assert launched.args == ("sw", config, asking.store, child.fenced, 5)
    assert launched.kwargs == ({"forced": True} if forced else {})


@pytest.mark.feature("forced-master-launch-detached")
def test_the_child_of_a_forced_dispatch_adds_its_lines_after_a_result_nobody_read(asking: Any, child: Any) -> None:
    unread = asking.store.key("sw", "master-tick-result")
    asking.store.redis.set(unread, json.dumps(["spawned master of an earlier launch"]))
    master_tick_launch.start("sw", asking.store.config("sw"), asking.store, asking.runtime, 1, forced=True)
    master_tick_launch.run(asking.store, "sw", reserved(asking.store)["token"])
    lines = ["spawned master of an earlier launch", "spawned master in the asking thread"]
    assert master_tick_launch.start("sw", asking.store.config("sw"), asking.store, asking.runtime, 2) == lines
    assert len(asking.calls) == 1


@pytest.mark.feature("forced-master-launch-detached")
def test_a_forced_dispatch_beside_a_running_one_says_so_and_starts_no_second_child(asking: Any) -> None:
    config = asking.store.config("sw")
    assert master_tick_launch.start("sw", config, asking.store, asking.runtime, 1, forced=True) == DISPATCHED
    running = [master_tick_launch.RUNNING.format(slug="sw")]
    assert master_tick_launch.start("sw", config, asking.store, asking.runtime, 2, forced=True) == running
    assert (
        master_steps._respawn_front("sw", config, asking.store, asking.runtime, 3, lambda name: None, True) == running
    )
    assert master_tick_launch.start("sw", config, asking.store, asking.runtime, 4) == []
    assert len(asking.calls) == 1


@pytest.mark.feature("forced-master-launch-detached")
@pytest.mark.parametrize("state", ["stopping", "stopped"])
def test_a_forced_dispatch_of_a_stopping_swarm_starts_nothing_and_leaves_the_retiring_to_the_tick(
    asking: Any, state: str
) -> None:
    stopping = SimpleNamespace(state=state)
    assert master_tick_launch.start("sw", stopping, asking.store, asking.runtime, 1, forced=True) == []
    assert asking.calls == [] and not master_tick_launch.pending(asking.store, "sw")
    asking.inline.assert_not_called()


@pytest.mark.feature("forced-master-launch-detached")
def test_a_revive_of_the_front_door_dispatches_its_forced_launch_and_launches_nothing_itself(asking: Any) -> None:
    dropped: list[str] = []
    actions = master_steps._respawn_front(
        "sw", asking.store.config("sw"), asking.store, asking.runtime, 1, dropped.append, True
    )
    assert actions == DISPATCHED and dropped == []
    asking.inline.assert_not_called()
    assert reserved(asking.store)["forced"] is True


@pytest.mark.feature("forced-master-launch-detached")
def test_an_unforced_respawn_of_the_front_door_still_launches_in_its_own_thread(asking: Any) -> None:
    config = asking.store.config("sw")
    actions = master_steps._respawn_front("sw", config, asking.store, asking.runtime, 1, lambda name: None)
    assert actions == ["spawned master in the asking thread"] and asking.calls == []
    asking.inline.assert_called_once_with("sw", config, asking.store, asking.runtime, 1)


@pytest.mark.feature("forced-master-launch-detached")
def test_the_night_watch_respawn_dispatches_its_forced_launch_and_launches_nothing_itself(
    asking: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.swarm.health import night_watch

    monkeypatch.setattr(night_watch, "run", lambda watch: watch.respawn())
    monkeypatch.setattr(night_watch, "authorized", lambda: True)
    monkeypatch.setattr(night_watch.tick_master, "finish_dead_starting", lambda *args: ["finished a dead start"])
    actions = master_steps._night_watch("sw", asking.store, tasks(), asking.runtime, {}, 1, False)
    assert actions == ["finished a dead start", *DISPATCHED]
    asking.inline.assert_not_called()
    assert reserved(asking.store)["forced"] is True


@pytest.mark.feature("forced-master-launch-detached")
def test_the_live_revive_run_gives_up_before_the_lease_of_the_master_launch_lock_ends(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scene = Scene(monkeypatch, "the next master gets no pane")
    run = revive_smoke.Play(scene, lambda text: None)
    with pytest.raises(smoke.Red, match=f"not within {revive_smoke.BACK_S:g} s: the next master, whole"):
        run.run()
    waited = scene.now - run.times["slave woken"]
    assert revive_smoke.BACK_S - 1 <= waited < master_lock.LEASE_MS / 1000
