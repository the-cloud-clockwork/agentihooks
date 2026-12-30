from dataclasses import replace
from types import SimpleNamespace
from typing import Any, cast

import pytest

from scripts.swarm import automated_gc, launch_check
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from scripts.tick.steps.claims import Runtime
from tests.store_double import StoreDouble

AT = 1_798_400_000_000
MISS = {"profile": {"expected": "engineer", "actual": "master"}}


@pytest.fixture
def store() -> RedisStore:
    store = RedisStore(StoreDouble())
    store.create(SwarmConfig("sw", "/repo", max_eng=1, max_ci=0, max_plan=0))
    return store


def checked(store: RedisStore, task: str, state: str = "working", held: bool = False, at: int = AT) -> AgentRecord:
    agent = AgentRecord(f"engineer@a1b2c3-{task}", "eng", task, state=state)
    store.put_agent("sw", agent)
    launch_check.record(store, "sw", agent, MISS, at, 1, held=held)
    return agent


def cleanup(store: RedisStore, at: int = AT + 1) -> list[str]:
    return automated_gc.run("sw", store, SimpleNamespace(), cast(Runtime, SimpleNamespace()), at)


@pytest.mark.feature("swarm-launch-check")
def test_held_launch_keeps_its_report_and_is_judged() -> None:
    store = RedisStore(StoreDouble())
    store.create(SwarmConfig("sw", "/repo", max_eng=1, max_ci=0))
    agent = checked(store, "held", held=True)
    assert launch_check.report(store, "sw", agent.task)["held"] is True
    assert launch_check.judged(store, "sw", [agent]) == {agent.name}


@pytest.mark.feature("swarm-launch-check")
@pytest.mark.parametrize("ended", ["ended", "finished", "absent"])
def test_cleanup_drops_the_report_once_its_task_has_no_current_agent(store: RedisStore, ended: str) -> None:
    agent = checked(store, "gone", state=ended)
    if ended == "absent":
        store.drop_agent("sw", agent.name)
    cleanup(store)
    assert launch_check.report(store, "sw", agent.task) == {}


@pytest.mark.feature("swarm-launch-check")
def test_cleanup_preserves_live_and_held_tasks_even_after_an_older_agent_ended(store: RedisStore) -> None:
    live = checked(store, "live")
    held = checked(store, "held", held=True)
    store.put_agent("sw", replace(live, name="older", state="ended"))
    cleanup(store)
    assert launch_check.report(store, "sw", live.task)["state"] == "failed"
    assert launch_check.report(store, "sw", held.task)["held"] is True
    assert launch_check.judged(store, "sw", [held]) == {held.name}


@pytest.mark.feature("swarm-launch-check")
def test_cleanup_expires_old_reports_at_the_central_retention_age(store: RedisStore) -> None:
    agent = checked(store, "old")
    cleanup(store, AT + launch_check.REPORT_KEEP_MS)
    assert launch_check.report(store, "sw", agent.task) == {}


@pytest.mark.feature("swarm-launch-check")
def test_cleanup_drops_report_only_launch_and_its_display_index(store: RedisStore) -> None:
    agent = AgentRecord("engineer@a1b2c3-9999", "eng", "unbound")
    found = launch_check.record(store, "sw", agent, MISS, AT, 1)
    assert launch_check.reports(store, "sw", []) == [found]
    cleanup(store)
    assert launch_check.reports(store, "sw", []) == []
    assert not store.redis.smembers(store.key("sw", "launch-check-unbound"))


@pytest.mark.feature("swarm-launch-bounded-reads")
def test_cleanup_drains_the_backlog_in_pages_and_keeps_moving_past_live_tasks(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(launch_check, "REPORT_BATCH", 2)
    live = checked(store, "live", held=True)
    for number in range(12):
        checked(store, f"gone-{number}", state="ended")
    key = store.key("sw", "launch-check-reports")
    method = "hash_page" if hasattr(type(store.redis), "hash_page") else "hscan"
    scan, calls = getattr(store.redis, method), []

    def page(name: str, cursor: int = 0, **kwargs: Any) -> Any:
        if name == key:
            calls.append((cursor, kwargs.get("count")))
        return scan(name, cursor, **kwargs)

    monkeypatch.setattr(store.redis, method, page)
    cleanup(store)
    assert 1 < store.redis.hlen(key) < 13
    assert len(calls) == 1
    for _ in range(30):
        cleanup(store)
        if store.redis.hlen(key) == 1:
            break
    assert store.redis.hlen(key) == 1
    assert launch_check.judged(store, "sw", [live]) == {live.name}
    assert all(count == 2 for _, count in calls)
