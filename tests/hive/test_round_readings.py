"""One round of the hive service walks the process table, opens the quota readings, scans the sessions and reads the
history of a swarm once, and still decides on readings made anew."""

import json
import os
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from hooks.context import account_sessions, quota_usage
from scripts import terminate_agent
from scripts.events.config import BusConfig, QueuePolicy
from scripts.events.envelope import Envelope
from scripts.events.memory import open_bus
from scripts.hive import cli, daemon, headroom, lane_places, lanes, spoke
from scripts.swarm.store import RedisStore, SwarmConfig

pytestmark = pytest.mark.unit

MEASURE = headroom.measure
SLUG = "rig"
LANES = ("eng", "ci", "review", "plan")


@pytest.fixture
def redis() -> Any:
    from tests.store_double import StoreDouble

    return StoreDouble()


@pytest.fixture
def walks(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, dict[int, str]]]:
    """The tables the walks found; the process table holds this process as the one Claude session."""
    made: list[dict[str, dict[int, str]]] = []

    def walk() -> dict[str, dict[int, str]]:
        made.append({"claude": {os.getpid(): "one"}, "codex": {}})
        return made[-1]

    monkeypatch.setattr(account_sessions, "local_processes", walk)
    monkeypatch.setattr(headroom, "measure", MEASURE)
    return made


@pytest.fixture
def serve(monkeypatch: pytest.MonkeyPatch) -> Callable[[Callable[[], object]], None]:
    """Runs work as the hive service does, between the start of its threads and the end of its heartbeat loop."""

    def run(work: Callable[[], object]) -> None:
        monkeypatch.setattr(lanes, "serve", lambda environ: None)
        monkeypatch.setattr(daemon, "run", lambda connect: work())
        assert cli.main(["run"]) == 0

    return run


def lane(name: str, slots_left: Any = None, tasks: Any = None, bus: Any = None) -> spoke.Spoke:
    if bus is None:
        bus = Mock()
        bus.for_swarm.return_value = bus
        bus.state.return_value.get.return_value = None
        bus.queue.return_value.take.return_value = None
    config = spoke.SpokeConfig(SimpleNamespace(slug=SLUG), name, "hive-a", QueuePolicy(), slots_left=slots_left)
    return spoke.Spoke(config, bus, Mock(), tasks or Mock())


@pytest.mark.feature("hive-round-reads-once")
def test_the_lanes_and_the_presence_of_a_round_walk_the_process_table_once(
    redis: Any, walks: list[Any], serve: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hooks.observability import presence, token_monitor

    for module, name in ((presence, "hive"), (presence, "export_agents"), (token_monitor, "export_tokens")):
        monkeypatch.setattr(module, name, Mock())

    def work() -> None:
        for name in LANES:
            lane(name).poll()
        daemon.emit_presence(redis, "hive-a", 1)

    serve(work)
    assert len(walks) == 1


@pytest.mark.feature("hive-round-reads-once")
def test_a_heartbeat_walks_the_process_table_once(
    redis: Any, walks: list[Any], serve: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    report = {"slots": [], "interactive": {}, "repos": [], "sessions": {}, "quota": {}}
    monkeypatch.setattr(daemon, "observe", lambda **_: report)
    serve(lambda: daemon.beat(redis, "machine"))
    assert len(walks) == 1


@pytest.mark.feature("hive-round-reads-once")
def test_a_shared_process_table_is_walked_again_past_its_age(
    walks: list[Any], serve: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.hive.process_table import AGE_S, TABLE

    now = [100.0]
    monkeypatch.setattr(TABLE, "clock", lambda: now[0])
    counts: list[int] = []

    def work() -> None:
        for later in (0.0, AGE_S, AGE_S + 0.1):
            now[0] = 100.0 + later
            TABLE.read()
            counts.append(len(walks))

    serve(work)
    assert (AGE_S, counts) == (5.0, [1, 1, 2])


@pytest.mark.feature("hive-round-reads-once")
def test_a_session_that_handed_off_leaves_the_shared_table_at_once(
    walks: list[Any], serve: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.hive.process_table import TABLE

    handed: set[int] = set()
    monkeypatch.setattr(account_sessions, "handed_off_pids", lambda: handed)
    found: list[Any] = []

    def work() -> None:
        found.append(TABLE.read())
        handed.add(os.getpid())
        found.append(TABLE.read())

    serve(work)
    assert found == [{"claude": {os.getpid(): "one"}, "codex": {}}, {"claude": {}, "codex": {}}]
    assert len(walks) == 1


@pytest.mark.feature("hive-round-reads-once")
def test_a_process_that_ended_leaves_the_shared_table_at_once(serve: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.hive.process_table import TABLE

    child = subprocess.Popen(["sleep", "60"])
    monkeypatch.setattr(account_sessions, "local_processes", lambda: {"claude": {}, "codex": {child.pid: "one"}})
    found: list[Any] = []

    def work() -> None:
        found.append(TABLE.read()["codex"])
        child.kill()
        child.wait()
        found.append(TABLE.read()["codex"])

    serve(work)
    assert found == [{child.pid: "one"}, {}]


@pytest.mark.feature("hive-round-reads-once")
def test_a_process_that_is_no_hive_service_walks_the_table_at_every_read(walks: list[Any], serve: Any) -> None:
    from scripts.hive.process_table import TABLE

    serve(TABLE.read)
    TABLE.read()
    TABLE.read()
    assert len(walks) == 3


def offered() -> Any:
    bus = open_bus(BusConfig(), clock=lambda: 0)
    data = {"lane": "eng", "generation": 0, "quota": {}}
    event = Envelope("ready-a", "task.ready", SLUG, "task", "task-a", 0, 12, "readiness", data)
    bus.queue("swarm.rig.ready.eng", QueuePolicy()).offer(event)
    return bus


@pytest.mark.parametrize("opened, outcome", [(0, "withdrawn"), (1, "empty")])
@pytest.mark.feature("hive-round-reads-once")
def test_an_offer_at_hand_is_judged_on_a_table_walked_anew(
    walks: list[Any], serve: Any, monkeypatch: pytest.MonkeyPatch, opened: int, outcome: str
) -> None:
    bus = offered()
    tasks = Mock()
    tasks.request.return_value = None
    monkeypatch.setattr("scripts.swarm.readiness.Source.snapshot", lambda self, slug: None)

    def left(measured: dict[str, Any] | None) -> spoke.SlotsLeft:
        assert measured is not None
        free = 2 - measured["agents"]["claude"]
        return spoke.SlotsLeft(free, free, "sessions of the machine")

    def walk() -> dict[str, dict[int, str]]:
        found = {os.getpid(): "one"} | ({os.getppid(): "two"} if walks and opened else {})
        walks.append(found)
        return {"claude": found, "codex": {}}

    def roomy(now_ms: int, previous: dict[str, Any] | None = None) -> dict[str, Any]:
        from scripts.hive.process_table import TABLE

        agents = {harness: len(pids) for harness, pids in TABLE.read().items()}
        return {"cpus": 64, "load5": 0.0, "available_mb": 10**6, "total_mb": 10**6, "agents": agents}

    monkeypatch.setattr(account_sessions, "local_processes", walk)
    monkeypatch.setattr(headroom, "measure", roomy)
    found: list[str] = []
    serve(lambda: found.append(lane("eng", left, tasks, bus).poll()))
    bus.close()
    assert (found, len(walks), tasks.request.called) == ([outcome], 2, not opened)


@pytest.mark.feature("hive-round-reads-once")
def test_a_beat_opens_each_saved_quota_reading_once(
    redis: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "quota_usage"
    folder.mkdir()
    monkeypatch.setattr(quota_usage, "AGENTIHOOKS_HOME", tmp_path)
    for name in ("one", "two"):
        reading = {"updated_at": time.time(), "account": name, "rate_limits": {"seven_day": {"used_percentage": 1}}}
        (folder / f"{name}.json").write_text(json.dumps(reading))
    opened: list[str] = []
    read_text = Path.read_text

    def counted(self: Path, *args: Any, **kwargs: Any) -> str:
        if self.parent == folder:
            opened.append(self.stem)
        return read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", counted)
    monkeypatch.setattr(daemon.master_claude_login, "logins", lambda: {1: "one", 2: "two"})

    def observe(**_: Any) -> dict[str, Any]:
        assert [quota_usage.latest_snapshot(name) is None for name in ("one", "two", "three")] == [False, False, True]
        return {"slots": [], "interactive": {}, "repos": [], "sessions": {}, "quota": {}}

    monkeypatch.setattr(daemon, "observe", observe)
    daemon.beat(redis, "machine")
    assert sorted(opened) == ["one", "two"]


@pytest.mark.feature("hive-round-reads-once")
def test_an_execution_report_scans_the_open_sessions_once(redis: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    scans: list[int] = []
    monkeypatch.setattr(terminate_agent, "processes", lambda proc: scans.append(1) or {})
    monkeypatch.setattr(terminate_agent, "_registry", dict)
    herdr = Mock()
    herdr.live_names.side_effect = lambda others: (
        {found.name for found in terminate_agent.sessions()} | {found.name for found in terminate_agent.sessions()}
    )
    assert daemon.execution_report(redis, "machine", herdr)["names"] == []
    assert len(scans) == 1
    terminate_agent.sessions()
    assert len(scans) == 2


@pytest.mark.feature("hive-round-reads-once")
def test_the_lanes_of_a_pass_read_the_history_of_a_swarm_once(redis: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    store = RedisStore(redis)
    store.create(SwarmConfig(SLUG, "/repo", 1, 1, engine="events", scaling="manual"))
    monkeypatch.setattr(lane_places, "_cap", lambda store, slug, lane: 1)
    reads: list[str] = []
    lrange = redis.lrange

    def counted(key: str, first: int, last: int) -> list[str]:
        reads.append(key)
        return lrange(key, first, last)

    monkeypatch.setattr(redis, "lrange", counted)
    count = lanes.HiveCount(store, "hive-a")
    for name in LANES:
        assert count.places(SLUG, name) == lane_places.Places(name, 0, 1)
    assert reads == [store.key(SLUG, lane_places.HISTORY)]
    count.swarm_room(SLUG, "engineer-1")
    count.places(SLUG, "eng")
    count.renew()
    count.places(SLUG, "eng")
    assert len(reads) == 3
