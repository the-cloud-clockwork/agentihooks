import json
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest

from scripts.swarm import lease, tick
from scripts.swarm.health import night_watch
from scripts.swarm.store import AgentRecord, RedisStore
from scripts.tick.steps import masters
from tests.swarm.test_night_watch import MINUTE, NOW, SLUG, Rig, enforce, run
from tests.swarm.test_night_watch import store as store

pytestmark = pytest.mark.unit


@pytest.mark.feature("night-watch-worker-freshness")
@pytest.mark.parametrize("changed", ["marks", "seat", "lease", "deadline", "none"])
def test_night_watch(store: RedisStore, monkeypatch: pytest.MonkeyPatch, changed: str) -> None:
    enforce(store)
    rig = Rig()
    for minute in (0, 4, 8):
        run(store, rig, NOW + minute * MINUTE)
    store.put_agent(SLUG, AgentRecord("boss", "master", "master", started_at=NOW, state="starting", seat="master@sw"))
    current = [lease.Lease("first", 1, NOW + 100 * MINUTE)]
    monkeypatch.setattr(lease, "current", lambda *_: current[0])
    started = []

    def master(*args: Any, **kwargs: Any) -> list[str]:
        assert next(agent for agent in store.agents(SLUG) if agent.name == "boss").state == "finished"
        started.append((args, kwargs))
        return ["spawned once"]

    @contextmanager
    def placement() -> Iterator[None]:
        if changed == "marks":
            marks = night_watch.read(store, SLUG)
            marks["generation"] += 1
            marks["newer"] = True
            store.redis.set(store.key(SLUG, night_watch.KEY), json.dumps(marks))
        elif changed == "seat":
            store.put_agent(SLUG, AgentRecord("replacement", "master", "master", seat="master@sw"))
        elif changed == "lease":
            current[0] = lease.Lease("replacement", 2, current[0].expires_at)
        elif changed == "deadline":
            application = night_watch.CURRENT.get()
            assert application is not None
            application.deadline.expires_at = 0
        yield

    monkeypatch.setattr(tick, "PLACING", placement())
    monkeypatch.setattr(tick, "_master", master)
    monkeypatch.setattr(tick.master_start, "read", lambda *_: {"alerted": True})
    store.redis.set(store.key(SLUG, "master-start"), "preserve until authorized")
    actions = masters._night_watch(SLUG, store, rig.ledger, rig.runtime, {"tasks": []}, NOW + 10 * MINUTE, False)

    if changed == "none":
        assert len(started) == 1
        assert actions.index("finished dead lead boss (starting)") < actions.index("spawned once")
        assert store.redis.get(store.key(SLUG, "master-start")) is None
        run(store, rig, NOW + 11 * MINUTE)
        assert rig.respawned == []
    else:
        assert started == []
        assert next(agent for agent in store.agents(SLUG) if agent.name == "boss").state == "starting"
        assert any("stale" in action for action in actions)
        assert store.redis.get(store.key(SLUG, "master-start")) == "preserve until authorized"


@pytest.mark.feature("night-watch-worker-freshness")
def test_a_child_reply_after_the_step_deadline_has_no_parent_effect(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    from contextlib import nullcontext

    from scripts.tick import cpu_worker
    from scripts.tick.deadline import Deadline

    enforce(store)
    rig = Rig()
    for minute in (0, 4, 8):
        run(store, rig, NOW + minute * MINUTE)
    store.put_agent(SLUG, AgentRecord("boss", "master", "master", started_at=NOW, state="starting", seat="master@sw"))
    clock = [0.0]
    parent = Deadline.after(22, clock=lambda: clock[0])
    observed = []
    execute = cpu_worker.WORKER.run

    def reply(name: str, payload: Any, deadline: Deadline) -> cpu_worker.Reply:
        observed.append(deadline.remaining)
        result = execute(name, payload, deadline)
        clock[0] = 23.0
        return result

    monkeypatch.setattr(cpu_worker.WORKER, "run", reply)
    monkeypatch.setattr(tick, "PLACING", nullcontext())
    launched = []
    monkeypatch.setattr(tick, "_master", lambda *args, **kwargs: launched.append(args) or ["spawned"])
    values = {
        "slug": SLUG,
        "store": store,
        "ledger": rig.ledger,
        "runtime": rig.runtime,
        "doc": {"tasks": []},
        "now_ms": NOW + 10 * MINUTE,
        "sleeping": False,
        "deadline": parent,
    }
    actions = masters._night_watch_step(tick, values.__getitem__)

    assert observed == [22.0]
    assert launched == []
    assert rig.ledger.alerts == []
    assert next(agent for agent in store.agents(SLUG) if agent.name == "boss").state == "starting"
    assert any("stale" in action for action in actions)


@pytest.mark.feature("night-watch-worker-freshness")
@pytest.mark.parametrize("fails", [False, True])
def test_the_parent_deadline_scope_is_reset(monkeypatch: pytest.MonkeyPatch, fails: bool) -> None:
    from scripts.tick.deadline import Deadline

    parent = Deadline.after(22)

    def observe(*args: Any) -> list[str]:
        assert night_watch.PARENT_DEADLINE.get() is parent
        if fails:
            raise ValueError("refused")
        return ["observed"]

    monkeypatch.setattr(tick, "_night_watch", observe)
    values: dict[str, Any] = dict.fromkeys(("slug", "store", "ledger", "runtime", "doc", "now_ms", "sleeping"))
    values["deadline"] = parent
    if fails:
        with pytest.raises(ValueError, match="refused"):
            masters._night_watch_step(tick, values.__getitem__)
    else:
        assert masters._night_watch_step(tick, values.__getitem__) == ["observed"]
    assert night_watch.PARENT_DEADLINE.get() is None
