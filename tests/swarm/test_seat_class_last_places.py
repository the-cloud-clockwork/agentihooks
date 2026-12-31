"""A seat of a class on a claude ai login is watched, protected, freed and refused a pod as a master is; no other is."""

from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from scripts import master_claude_login as login
from scripts.handoff import transfers
from scripts.hive import launch, login_screens
from scripts.routing import login_clock_holders as holders
from scripts.swarm import agent_lists, idle, naming, resume, revoked_seats, seat_classes, snapshot
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from scripts.swarm.tick import SpawnError
from scripts.swarm_v2.runtime.base import SpawnRequest, Status
from scripts.tick.steps.agents import _reap  # pyright: ignore[reportPrivateUsage]
from tests.hive.test_controller_launch import setup as setup
from tests.hive.test_placement_role_census import _report, _start  # pyright: ignore[reportPrivateUsage]
from tests.hive.test_placement_role_census import census as census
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


def _seat(store: RedisStore, row: dict[str, str], route: str, harness: str, hive: str = "hive-b") -> AgentRecord:
    if row:
        store.update("sw", classes={"expert": row})
    agent = replace(EXPERT, name=store.next_name("sw", "expert"), route_kind=route, harness=harness, hive=hive)
    return store.start_execution("sw", agent, "")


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
    agent, runtime = _seat(store, ROW, "interactive", "claude", hive=""), FakeRuntime()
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


@pytest.fixture
def kept(monkeypatch: pytest.MonkeyPatch) -> None:
    """The lineage and the handoff of a dead expert, which its reopening reads."""
    monkeypatch.setattr(resume.expert_lineage, "resumed", lambda store, slug, agent: agent)
    monkeypatch.setattr(resume, "continuity_text", lambda *_: "")


@pytest.mark.usefixtures("kept")
@pytest.mark.feature("seat-class-last-places")
@pytest.mark.parametrize("asked", ["on-a-login", "on-the-pool"])
@pytest.mark.parametrize("room", [True, False])
def test_a_dead_class_seat_reopens_by_the_quota_of_the_route_it_ran_on(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, asked: str, room: bool
) -> None:
    on_login = asked == "on-a-login"
    agent = replace(_seat(store, ROW, "interactive" if on_login else "subscription", "claude"), conversation_id="c1")
    monkeypatch.setattr(login, "logins", lambda: {2: "second", 3: "third"})
    monkeypatch.setattr(login, "drained", lambda account, now: on_login and not room)
    runtime = Mock(live_names=set[str])
    runtime.resume.side_effect = SpawnError("reached")
    context = resume.RestoreContext(runtime, NOW, "ledger", lambda *_: room if not on_login else not room)
    outcome = resume._attempt(store, "sw", agent, str(tmp_path), context, _restored(store, agent))  # pyright: ignore[reportPrivateUsage]
    refused = seat_classes.NO_ROOM if on_login else "account third out of quota"
    assert outcome.reason == ("resume failed to start: reached" if room else refused)


@pytest.mark.usefixtures("kept")
@pytest.mark.feature("seat-class-last-places")
@pytest.mark.parametrize(("room", "said"), [(True, "reached"), (False, "started anew")])
def test_a_class_seat_lost_in_an_outage_reopens_by_the_quota_of_its_login(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, room: bool, said: str
) -> None:
    agent = replace(_seat(store, ROW, "master-login", "claude"), conversation_id="c1")
    monkeypatch.setattr(login, "logins", lambda: {2: "second", 3: "third"})
    monkeypatch.setattr(login, "drained", lambda account, now: not room)
    monkeypatch.setattr(resume.agent_choice, "account_has_quota", lambda *_: not room)
    monkeypatch.setattr(snapshot, "worktrees", lambda repo, names: {agent.name: str(tmp_path)})
    monkeypatch.setattr(resume, "_recovery_current", lambda *_: True)
    monkeypatch.setattr(resume, "_restart_from_handoff", lambda *_: "started anew")
    context = Mock(at=NOW)
    context.runtime.resume.side_effect = SpawnError("reached")
    assert resume._recover_process(store, "sw", agent, None, context, "go on") == said  # pyright: ignore[reportPrivateUsage]


def _restored(store: RedisStore, agent: AgentRecord) -> dict[str, Any]:
    return transfers.record(store, "sw", agent, "restore", "", NOW)


def _expert(census: Any, route: str) -> AgentRecord:
    census.store.update(census.config.slug, classes={"expert": {"login": "slots"}})
    agent = _start(census, "expert", 20)
    census.store.put_agent(census.config.slug, replace(agent, route_kind=route))
    return agent


@pytest.mark.feature("seat-class-last-places")
@pytest.mark.parametrize("route", ["master-login", "interactive"])
@pytest.mark.parametrize(("masters", "strangers"), [(0, 1), (1, 1), (1, 0), (0, 0)])
def test_an_expert_on_a_login_is_no_master_in_the_count_of_its_hive(
    census: Any, route: str, masters: int, strangers: int
) -> None:
    seated = [_start(census, "master", index + 1) for index in range(masters)]
    ran = [agent.execution_id for agent in [*seated, _expert(census, route)]]
    _report(census, len(ran) + strangers, ran, markers=len(ran))
    assert launch.loaded_hives(census.store)[0]["agents"] == 1 + strangers


@pytest.mark.feature("seat-class-last-places")
def test_a_process_beside_an_expert_on_a_login_is_counted_while_a_list_is_unreadable(census: Any) -> None:
    expert = _expert(census, "master-login")
    _report(census, 2, [expert.execution_id], markers=1)
    slug = census.config.slug
    listed = agent_lists.Listed({slug: census.store.agents(slug)}, {}, {"torn": "broken"})
    assert agent_lists.unlisted(census.store.redis, "workstation", listed, 12) == 1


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
