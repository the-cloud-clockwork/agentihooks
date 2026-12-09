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
@pytest.mark.parametrize("dead", [False, True])
def test_night_watch(store: RedisStore, monkeypatch: pytest.MonkeyPatch, changed: str, dead: bool) -> None:
    enforce(store)
    rig = Rig()
    for minute in (0, 4, 8):
        run(store, rig, NOW + minute * MINUTE)
    if dead:
        store.put_agent(
            SLUG, AgentRecord("boss", "master", "master", started_at=NOW, state="starting", seat="master@sw")
        )
    current = [lease.Lease("first", 1, NOW + 100 * MINUTE)]
    monkeypatch.setattr(lease, "current", lambda *_: current[0])
    started = []

    def master(*args: Any, **kwargs: Any) -> list[str]:
        if dead:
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
        assert "spawned once" in actions
        if dead:
            assert actions.index("finished dead lead boss (starting)") < actions.index("spawned once")
        assert store.redis.get(store.key(SLUG, "master-start")) is None
        run(store, rig, NOW + 11 * MINUTE)
        assert rig.respawned == []
    else:
        assert started == []
        if dead:
            assert next(agent for agent in store.agents(SLUG) if agent.name == "boss").state == "starting"
        assert any("stale" in action for action in actions)
        assert store.redis.get(store.key(SLUG, "master-start")) == "preserve until authorized"
