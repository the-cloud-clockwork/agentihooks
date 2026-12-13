import json
from collections.abc import Callable
from typing import Any

import pytest

from scripts.swarm import lease
from scripts.swarm.health import night_watch
from scripts.swarm.store import AgentRecord, RedisStore
from scripts.tick import cpu_worker
from scripts.tick.deadline import Deadline
from tests.swarm.test_night_watch import MINUTE, NOW, SLUG, Rig, enforce, run
from tests.swarm.test_night_watch import store as store

pytestmark = pytest.mark.unit


def _intercept(monkeypatch: pytest.MonkeyPatch, change: Callable[[], None]) -> list[int]:
    original = cpu_worker.WORKER.run
    children = []

    def execute(name: str, payload: Any, deadline: Deadline) -> cpu_worker.Reply:
        reply = original(name, payload, deadline)
        children.append(reply.pid)
        change()
        return reply

    monkeypatch.setattr(cpu_worker.WORKER, "run", execute)
    return children


@pytest.mark.feature("night-watch-worker-freshness")
@pytest.mark.parametrize("changed", ["marks", "seat", "lease", "gate"])
def test_parent_rejects_a_decision_after_authority_changes(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch, changed: str
) -> None:
    enforce(store)
    rig = Rig()
    run(store, rig, NOW)
    run(store, rig, NOW + 4 * MINUTE)
    run(store, rig, NOW + 8 * MINUTE)
    initial = lease.Lease("first", 1, NOW + 100 * MINUTE)
    current = [initial]
    monkeypatch.setattr(lease, "current", lambda *_: current[0])

    def change() -> None:
        if changed == "marks":
            marks = night_watch.read(store, SLUG)
            marks["generation"] = marks.get("generation", 0) + 1
            marks["newer"] = True
            store.redis.set(store.key(SLUG, night_watch.KEY), json.dumps(marks))
        elif changed == "seat":
            store.put_agent(SLUG, AgentRecord("replacement", "master", "master", seat="master@sw"))
        elif changed == "lease":
            current[0] = lease.Lease("successor", 2, initial.expires_at)
        else:
            store.update(SLUG, gates={"nightwatch": "off"})

    children = _intercept(monkeypatch, change)
    actions = run(store, rig, NOW + 10 * MINUTE)

    assert children
    assert rig.respawned == []
    assert rig.ledger.alerts == []
    assert any("stale" in action for action in actions)
    if changed == "marks":
        assert night_watch.read(store, SLUG)["newer"] is True


@pytest.mark.feature("night-watch-worker-freshness")
def test_a_worker_timeout_has_no_parent_effect_and_the_next_pass_recovers(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    enforce(store)
    rig = Rig()
    run(store, rig, NOW)
    run(store, rig, NOW + 4 * MINUTE)
    run(store, rig, NOW + 8 * MINUTE)
    marks = night_watch.read(store, SLUG)

    def timeout(name: str, payload: Any, deadline: Deadline) -> cpu_worker.Reply:
        raise cpu_worker.WorkerTimeout("night watch expired")

    with monkeypatch.context() as patch:
        patch.setattr(cpu_worker.WORKER, "run", timeout)
        actions = run(store, rig, NOW + 10 * MINUTE)

    assert rig.respawned == []
    assert rig.ledger.alerts == []
    assert night_watch.read(store, SLUG) == marks
    assert any("expired" in action for action in actions)
    run(store, rig, NOW + 10 * MINUTE)
    run(store, rig, NOW + 11 * MINUTE)
    assert rig.respawned == [NOW + 10 * MINUTE]


@pytest.mark.feature("master-revive-shared-budget")
def test_a_due_night_watch_respawn_waits_five_minutes_after_a_slave_revive(store: RedisStore) -> None:
    enforce(store)
    rig = Rig()
    run(store, rig, NOW)
    run(store, rig, NOW + 4 * MINUTE)
    run(store, rig, NOW + 8 * MINUTE)
    assert night_watch.take_respawn(store, SLUG, "master", NOW + 9 * MINUTE) == 0
    run(store, rig, NOW + 10 * MINUTE)
    run(store, rig, NOW + 13 * MINUTE)
    assert rig.respawned == []
    run(store, rig, NOW + 14 * MINUTE)
    assert rig.respawned == [NOW + 14 * MINUTE]
    assert night_watch.read(store, SLUG)["respawns"] == [NOW + 9 * MINUTE, NOW + 14 * MINUTE]


@pytest.mark.feature("night-watch-decisions-deterministic")
@pytest.mark.parametrize("mode", ["enforce", "observe", "off"])
def test_worker_decisions_match_the_recorded_in_process_watch(store: RedisStore, mode: str) -> None:
    import os

    store.update(SLUG, gates={"nightwatch": mode})
    marks = {"at": NOW + 9 * MINUTE, night_watch.SEAT: {"since": NOW}}
    store.redis.set(store.key(SLUG, night_watch.KEY), json.dumps(marks))
    actual_rig = Rig()
    at = NOW + 10 * MINUTE
    text = "The front door master seat of swarm sw has been empty for 10 minutes: no master launched"
    expected_actions = {
        "enforce": ["respawned the master", f"raised the seat alert: {text}"],
        "observe": [
            "night watch gate not at deny: would respawn the front door master, "
            "front door master seat empty 10 minutes: no master launched",
            f"night watch gate not at deny: would raise the seat alert: {text}",
        ],
        "off": [],
    }[mode]
    expected_marks = {
        "at": at,
        "seat": {"since": NOW, "minutes": 10, "why": "no master launched"},
    }
    if mode != "off":
        expected_marks["seat"].update(respawned=at, **{"raised" if mode == "enforce" else "logged": at})
        expected_marks["respawns"] = [at]
    expected_alerts = [("seat", text)] if mode == "enforce" else []
    watch = night_watch.Watch(
        store,
        SLUG,
        actual_rig.ledger,
        actual_rig.runtime,
        {"tasks": []},
        at,
        False,
        lambda: ["respawned the master"],
        {},
    )
    snapshot = night_watch.gather(watch, marks)
    snapshot["seats"] = night_watch.authority(watch)[2]
    first = cpu_worker.WORKER.run(cpu_worker.NIGHT_WATCH, snapshot, Deadline.after(10))
    second = cpu_worker.WORKER.run(cpu_worker.NIGHT_WATCH, snapshot, Deadline.after(10))
    assert first.pid != os.getpid()
    assert first.value == second.value
    actual_actions = run(store, actual_rig, at)
    actual_marks = night_watch.read(store, SLUG)
    actual_marks.pop("generation")
    assert actual_actions == expected_actions
    assert actual_marks == expected_marks
    assert actual_rig.ledger.alerts == expected_alerts


@pytest.mark.feature("night-watch-parent-no-legacy-decisions")
@pytest.mark.parametrize("name", ["_run", "_seat", "_spawn", "_merge", "_minutes", "_clear"])
def test_parent_has_no_unused_decision_functions(name: str) -> None:
    assert not hasattr(night_watch, name)
