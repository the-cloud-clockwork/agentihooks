"""A seat of a class on a claude ai login is watched, protected, freed and refused a pod as a master is; no other is."""

from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from scripts import master_claude_login as login
from scripts.handoff import transfers
from scripts.hive import login_screens
from scripts.routing import login_clock_holders as holders
from scripts.swarm import idle, naming, revoked_seats, seat_classes
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from scripts.swarm_v2.runtime.base import SpawnRequest, Status
from scripts.tick.steps.agents import _reap  # pyright: ignore[reportPrivateUsage]
from tests.swarm.test_master_stall import START, SlugLedger
from tests.swarm.test_tick import FakeRuntime
from tests.swarm.test_tick import store as store
from tests.test_swarm_v2_launch import OTHER_API, SLUG, World, pod_target

pytestmark = pytest.mark.unit

ROW = {"hives": "hive-b", "login": "slot:3", "remote": "on"}
POOL = {"hives": "hive-b", "login": "pool", "remote": "on"}
NOW = START + 60_000
EXPERT = AgentRecord(
    "expert@a1b2c3-0530",
    "expert",
    "expert-20",
    pane_id="w1:x1",
    harness="claude",
    account="third",
    started_at=START,
    seat="expert-20@sw",
    hive="hive-b",
    route_kind="master-login",
)
CASES = [
    pytest.param(ROW, "master-login", "claude", True, id="hub-ordered-on-a-slot"),
    pytest.param(ROW, "interactive", "claude", True, id="started-here-on-a-slot"),
    pytest.param({}, "master-login", "claude", True, id="setting-taken-back-while-it-runs"),
    pytest.param(POOL, "interactive", "claude", False, id="pool-class-on-the-bare-login"),
    pytest.param({}, "interactive", "claude", False, id="no-class-on-the-bare-login"),
    pytest.param(ROW, "subscription", "claude", False, id="slot-class-still-on-a-pool-account"),
    pytest.param(ROW, "interactive", "codex", False, id="codex"),
]


@pytest.fixture(autouse=True)
def alone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("hooks.config.AGENTIHOOKS_HOME", tmp_path / "ah")
    monkeypatch.setattr(
        seat_classes.agent_class, "of_agent", lambda lane, profile: naming.TYPES.get(lane, "unclassified")
    )


def _seat(store: RedisStore, row: dict[str, str], route: str, harness: str) -> AgentRecord:
    if row:
        store.update("sw", classes={"expert": row})
    agent = replace(EXPERT, route_kind=route, harness=harness)
    store.put_agent("sw", agent)
    return agent


@pytest.mark.feature("seat-class-last-places")
@pytest.mark.parametrize(("row", "route", "harness", "held"), CASES)
def test_the_login_screen_watch_reads_a_class_on_a_login(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch, row: dict[str, str], route: str, harness: str, held: bool
) -> None:
    agent = _seat(store, row, route, harness)
    monkeypatch.setattr(login_screens, "RedisStore", lambda redis: store)
    herdr = Mock()
    herdr.live_names.return_value = {agent.name}
    found = [one.name for _, one in login_screens.sessions(Mock(), herdr)]
    assert found == ([agent.name] if held else [])


@pytest.mark.feature("seat-class-last-places")
@pytest.mark.parametrize(("row", "route", "harness", "held"), CASES)
def test_the_login_clock_leaves_the_slot_of_a_running_class_alone(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch, row: dict[str, str], route: str, harness: str, held: bool
) -> None:
    agent = _seat(store, row, route, harness)
    monkeypatch.setattr(login, "logins", lambda: {2: "second", 3: "third"})
    monkeypatch.setattr(login, "holders", lambda folder: {})
    monkeypatch.setattr(login, "readers", lambda: {})
    monkeypatch.setattr(holders.terminate_agent, "sessions", lambda: [])
    monkeypatch.setattr(holders.swarm_store, "connect", lambda environ: store)
    monkeypatch.setattr(holders.registry, "hives", lambda redis: [])
    monkeypatch.setattr(holders.machine, "recorded", lambda redis: set())
    monkeypatch.setattr(holders.machine, "removed", lambda redis: {})
    assert holders.snapshot().protected == ({3: f"{agent.name} on hive-b"} if held else {})


@pytest.mark.feature("seat-class-last-places")
@pytest.mark.parametrize(("row", "route", "harness", "held"), CASES)
def test_a_refused_login_is_read_for_a_class_on_a_login(
    store: RedisStore, row: dict[str, str], route: str, harness: str, held: bool
) -> None:
    agent = _seat(store, row, route, harness)
    found = idle.RefusedLogin(slot=3, silent=True, words=[], at=NOW)
    idle.refuse_login(store.redis, "sw", agent.name, found)
    assert revoked_seats.refused_login(store, "sw", agent, NOW) == (found if held else None)


@pytest.mark.feature("seat-class-last-places")
def test_a_class_seat_on_a_refused_login_is_freed_with_the_handoff_of_its_task(store: RedisStore) -> None:
    agent, runtime = _seat(store, ROW, "interactive", "claude"), FakeRuntime()
    store.seats.occupy(agent.seat, agent.name, START)
    runtime.live.add(agent.name)
    words = ["go on\n## now"]
    idle.refuse_login(store.redis, "sw", agent.name, idle.RefusedLogin(slot=3, silent=True, words=words, at=NOW))
    said = _reap("sw", store, SlugLedger([]), runtime, {}, NOW)
    assert said == [f"retired {agent.name}: master login slot 3 was refused"]
    assert runtime.killed == [agent.name] and store.agents("sw") == []
    [row] = transfers.list_transfers(store, "sw")
    assert (row["reason"], row["task"], row["seat"]) == (revoked_seats.REFUSED, "expert-20", agent.seat)
    assert row["next"] == "Answer the operator's words quoted under Stopped at before anything else."
    assert "Continue task expert-20" in row["handoff"] and "> go on\n> ## now" in row["handoff"]
    assert "workspace:expert-20/progress" in row["handoff"] and "inbox:expert" not in row["handoff"]


def _tick(world: World, lane: str, classes: dict[str, dict[str, str]], **task: Any) -> Any:
    config = SwarmConfig(SLUG, "agentihooks", 2, 0, api_url=OTHER_API, classes=classes)
    name = world.store.next_name(SLUG, lane)
    request = SpawnRequest(config, lane, name, {"id": "task", "seat": f"{lane}-1@{SLUG}", **task})
    return world.launcher.from_tick(request, world.terms, pod_target)


@pytest.mark.feature("seat-class-last-places")
@pytest.mark.parametrize("held", ["slots", "slot:3"])
def test_a_pod_takes_no_pool_account_for_a_class_on_a_login(monkeypatch: pytest.MonkeyPatch, held: str) -> None:
    world = World(monkeypatch)
    asked: list[str] = []
    world.launcher.accounts = lambda *given: asked.append(given[-1]) or "routed-key"
    outcome = _tick(world, "expert", {"expert": {**ROW, "login": held}})
    assert (outcome.status, outcome.detail) == (Status.UNAVAILABLE, seat_classes.NO_HIVE)
    assert asked == [] and world.runtime.requests == []


@pytest.mark.feature("seat-class-last-places")
@pytest.mark.parametrize(
    ("lane", "classes", "task"),
    [
        ("expert", {}, {}),
        ("expert", {"expert": POOL}, {}),
        ("expert", {"expert": ROW}, {"requires_harness": "codex"}),
        ("eng", {"expert": ROW}, {}),
    ],
)
def test_a_pod_routes_every_other_class_as_before(
    monkeypatch: pytest.MonkeyPatch, lane: str, classes: dict[str, dict[str, str]], task: dict[str, str]
) -> None:
    world = World(monkeypatch)
    asked: list[str] = []
    world.launcher.accounts = lambda *given: asked.append(given[-1]) or "routed-key"
    assert _tick(world, lane, classes, **task).status is Status.OK
    assert asked == [lane]
