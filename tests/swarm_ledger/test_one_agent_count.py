"""The home page, the Hives table and the hive list show one agent count for a hive."""

import json
import re
import time
from collections.abc import Callable
from dataclasses import replace
from typing import Any

import pytest

from scripts.hive import cli, headroom, registry
from scripts.swarm import commands
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from scripts.swarm_ledger.api import hives, monitor

SLUG, BOX = "sw", "box"
NODE = {"cpus": 16, "load5": 2.0, "available_mb": 40_000, "total_mb": 64_000, "pending": 0}
Places = Callable[[], tuple[int, int, int]]


@pytest.fixture
def now() -> int:
    return int(time.time() * 1000)


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch, now: int) -> RedisStore:
    from tests.store_double import StoreDouble

    monkeypatch.setattr(commands, "hive_id", lambda: "elsewhere")
    monkeypatch.setattr(cli, "_local_agents", lambda *_: {})
    held: Any = RedisStore(StoreDouble())
    held.create(SwarmConfig(SLUG, "agentihooks", 1, 1))
    registry.update(held.redis, BOX, ["ui=no", "name=hive-jr63", "max-agents=20"])
    registry.beat(held.redis, BOX, {"heartbeat_at": now})
    monkeypatch.setattr(cli, "redis_client", lambda: held.redis)
    monkeypatch.setattr(cli, "now_ms", lambda: now)
    return held


@pytest.fixture
def places(store: RedisStore, now: int, capsys: pytest.CaptureFixture[str]) -> Places:
    def read() -> tuple[int, int, int]:
        home = {row["name"]: row["agents"] for row in monitor.view(store, now)["hives"]["rows"]}
        table = {row["id"]: row["agents"] for row in hives.view(store, now)}
        capsys.readouterr()
        assert cli.main(["list"]) == 0
        line = next(line for line in capsys.readouterr().out.splitlines() if line.startswith(f"{BOX}\t"))
        assert "\tworkers=0 of " in line
        listed = re.search(r"\tagents=(\d+)\t", line)
        return home["hive-jr63"], table[BOX], int(listed.group(1)) if listed else -1

    return read


def agent(store: Any, lane: str, state: str = "working", harness: str = "claude") -> str:
    record = AgentRecord(
        store.next_name(SLUG, lane), lane, lane, harness=harness, seat=f"{lane}-{state}@{SLUG}", hive=BOX
    )
    started = store.start_execution(SLUG, record)
    store.put_agent(SLUG, replace(started, state=state))
    return started.name


def report(store: Any, at: int, claude: list[str], codex: list[str], interactive: int = 0) -> None:
    counts = {"claude": len(claude), "codex": len(codex)}
    reading = {**NODE, "agents": counts, "sessions": {"claude": claude, "codex": codex}, "measured_at": at}
    store.redis.set(headroom.key(BOX), json.dumps(reading))
    sessions = {"claude:luna": len(claude), "codex:sol": len(codex), "interactive:claude:luna": interactive}
    store.redis.set(f"{registry.key(BOX)}:sessions", json.dumps(sessions))


@pytest.mark.feature("one-agent-count-per-hive")
def test_a_finished_worker_with_an_open_session_and_a_session_outside_the_swarm_count_in_all_three_places(
    store: RedisStore, places: Places, now: int
) -> None:
    working, master, slave = agent(store, "eng"), agent(store, "master"), agent(store, "slave")
    finished = agent(store, "ci", "finished")
    agent(store, "plan", "starting", "")
    report(store, now, [working, master, slave, finished, ""], ["dash-critic"], interactive=2)

    assert places() == (7, 7, 7)


@pytest.mark.feature("one-agent-count-per-hive")
def test_a_triggered_agent_counts_once_before_and_after_its_session_is_read(
    store: RedisStore, places: Places, now: int
) -> None:
    report(store, now, [], [])
    assert places() == (0, 0, 0)
    name = agent(store, "eng", "launching")
    assert places() == (1, 1, 1)
    report(store, now, [name], [])
    assert places() == (1, 1, 1)


@pytest.mark.feature("one-agent-count-per-hive")
def test_a_finished_worker_stops_counting_once_its_session_is_closed(
    store: RedisStore, places: Places, now: int
) -> None:
    name = agent(store, "eng", "finished")
    report(store, now, [name], [])
    assert places() == (1, 1, 1)
    report(store, now, [], [])
    assert places() == (0, 0, 0)


@pytest.mark.parametrize("read", ["stale", "never"])
@pytest.mark.feature("one-agent-count-per-hive")
def test_a_hive_with_no_fresh_reading_shows_its_triggered_agents_in_all_three_places(
    store: RedisStore, places: Places, now: int, read: str
) -> None:
    name = agent(store, "eng")
    agent(store, "ci", "finished")
    if read == "stale":
        report(store, now - headroom.STALE_MS - 1, [name, "", ""], [])

    assert places() == (1, 1, 1)


@pytest.mark.feature("one-agent-count-per-hive")
def test_a_hive_held_in_a_long_beat_keeps_its_open_sessions_in_all_three_places(
    store: Any, places: Places, now: int
) -> None:
    store.redis.hset(registry.key(BOX), "beat_at", now - registry.BEAT_WINDOW_MS - 1)
    record: Any = registry.show(store.redis, BOX)
    assert not registry.live(record, now)
    report(store, now, [agent(store, "eng"), ""], [])

    assert places() == (2, 2, 2)


@pytest.mark.feature("one-agent-count-per-hive")
def test_the_home_total_and_its_split_count_the_sessions_outside_the_swarm(store: RedisStore, now: int) -> None:
    report(store, now, [agent(store, "eng"), ""], ["dash-critic"])

    assert monitor.view(store, now)["agents"] == {"total": 3, "of": 1, "claude": 2, "codex": 1}
