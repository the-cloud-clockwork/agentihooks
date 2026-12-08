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
            store.put_agent(SLUG, AgentRecord("replacement", "master", "master", generation=2, seat="master@sw"))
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
