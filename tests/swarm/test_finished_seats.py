"""A start ends the running session of a master or slave whose record is finished, and never one with a live record."""

from dataclasses import replace
from typing import Any

import pytest

from scripts.hub import reconciler
from scripts.swarm import idle, retire_watch
from scripts.swarm.store import MASTER, SLAVE, AgentRecord, RedisStore, SwarmConfig
from scripts.swarm.tick import _master
from scripts.swarm_v2 import master_fill, masters, slave_seats
from scripts.tick.deadline import Deadline
from scripts.tick.steps import agents as agent_steps
from scripts.tick.steps import masters as master_steps
from tests.swarm.test_tick import FakeRuntime

pytestmark = pytest.mark.unit

SLUG = "sw"
NOW = 1_800_000_000_000
OLD = "old-master"
WAITING = "the old master is still running, waiting for it to end before starting the next"


class Ordered(FakeRuntime):
    """A runtime whose sessions run on another hive: a retire is an order the hive answers one call later."""

    def __init__(self) -> None:
        super().__init__()
        self.ordered: set[str] = set()

    def retire(self, agent: AgentRecord, homes: Any = ()) -> bool:
        if agent.name in self.ordered:
            return super().retire(agent, homes)
        self.ordered.add(agent.name)
        return False


@pytest.fixture
def store() -> RedisStore:
    import fakeredis

    made = RedisStore(fakeredis.FakeRedis(server=fakeredis.FakeServer(), decode_responses=True))
    made.create(SwarmConfig(SLUG, "/repo", max_eng=1, max_ci=1))
    return made


def _seated(
    store: RedisStore, runtime: FakeRuntime, name: str = OLD, seat: str = MASTER, state: str = "finished"
) -> AgentRecord:
    """Record a running session in ``seat`` whose record is in ``state``."""
    lane = SLAVE if seat.startswith(SLAVE) else MASTER
    agent = AgentRecord(name, lane, seat, seat=f"{seat}@{SLUG}", state=state)
    store.put_agent(SLUG, agent)
    runtime.live.add(name)
    return agent


def _start(store: RedisStore, runtime: FakeRuntime, now_ms: int = NOW) -> list[str]:
    return _master(SLUG, store.config(SLUG), store, runtime, now_ms, forced=True)


@pytest.mark.feature("finished-seat-session-ended-before-start")
def test_a_forced_start_ends_the_finished_master_and_launches_the_next(store: RedisStore) -> None:
    runtime = FakeRuntime()
    _seated(store, runtime)
    assert WAITING not in _start(store, runtime)
    assert runtime.killed == [OLD] and len(runtime.masters) == 1


@pytest.mark.feature("finished-seat-session-ended-before-start")
def test_a_revive_of_the_front_door_ends_the_finished_master_and_launches_the_next(store: RedisStore) -> None:
    runtime = FakeRuntime()
    _seated(store, runtime)
    master_steps.respawn_seat(SLUG, store, runtime, MASTER, NOW, {})
    assert runtime.killed == [OLD] and len(runtime.masters) == 1


@pytest.mark.parametrize("state", ["working", "starting"])
@pytest.mark.feature("finished-seat-session-ended-before-start")
def test_a_start_never_ends_a_master_with_a_live_record(store: RedisStore, state: str) -> None:
    runtime = FakeRuntime()
    _seated(store, runtime, state=state)
    _start(store, runtime)
    assert runtime.killed == [] and runtime.masters == [] and runtime.live == {OLD}


@pytest.mark.feature("finished-seat-session-ended-before-start")
def test_a_start_never_ends_a_finished_master_the_operator_talks_to(store: RedisStore) -> None:
    runtime = FakeRuntime()
    _seated(store, runtime)
    idle.prompted(store.redis, SLUG, OLD, NOW - 1)
    assert _start(store, runtime) == [WAITING]
    assert runtime.killed == [] and runtime.masters == []


@pytest.mark.feature("finished-seat-session-ended-before-start")
def test_a_session_on_another_hive_holds_the_start_until_that_hive_ended_it(store: RedisStore) -> None:
    runtime = Ordered()
    _seated(store, runtime)
    assert _start(store, runtime) == [WAITING]
    assert runtime.ordered == {OLD} and runtime.masters == []
    assert [row["agent"] for row in retire_watch.rows(store, SLUG)] == [OLD]
    _start(store, runtime, NOW + 1)
    assert runtime.killed == [OLD] and len(runtime.masters) == 1


@pytest.mark.feature("finished-seat-session-ended-before-start")
def test_a_retire_that_ends_nothing_holds_the_start(store: RedisStore) -> None:
    runtime = FakeRuntime()
    _seated(store, runtime)
    runtime.duplicates.add(OLD)
    assert _start(store, runtime) == [WAITING]
    assert runtime.masters == [] and OLD in runtime.live


@pytest.mark.feature("finished-seat-session-ended-before-start")
def test_a_revive_of_a_numbered_seat_ends_its_finished_master_only(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    masters.MasterSeats(store.redis).set_count(SLUG, 3)
    monkeypatch.setattr(master_fill, "launch", lambda *args: f"spawned in {args[4]}")
    runtime = FakeRuntime()
    _seated(store, runtime, "old-2", "master-2")
    _seated(store, runtime, "old-3", "master-3")
    assert master_steps.respawn_seat(SLUG, store, runtime, "master-2", NOW, {}) == ["spawned in master-2"]
    assert runtime.killed == ["old-2"]


@pytest.mark.feature("finished-seat-session-ended-before-start")
def test_a_finished_master_beside_the_one_that_took_its_seat_is_left_to_the_reap(store: RedisStore) -> None:
    masters.MasterSeats(store.redis).set_count(SLUG, 2)
    runtime = FakeRuntime()
    _seated(store, runtime, "old-2", "master-2")
    _seated(store, runtime, "new-2", "master-2", state="working")
    master_fill.run(SLUG, store.config(SLUG), store, runtime, {}, NOW)
    assert runtime.killed == [] and runtime.masters == []


@pytest.mark.feature("finished-seat-session-ended-before-start")
def test_a_slave_seat_is_filled_once_its_finished_slave_was_ended(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.swarm import seat_crons, seat_launch

    started: list[str] = []
    monkeypatch.setattr(seat_crons, "on_slave_placed", lambda *args: None)
    monkeypatch.setattr(seat_crons, "on_slave_retired", lambda *args: None)
    monkeypatch.setattr(seat_launch, "start", lambda *args: started.append(args[4].name) or [])
    runtime = FakeRuntime()
    front = _seated(store, runtime, "new-master", state="working")
    store.put_agent(SLUG, replace(front, harness="claude", model="opus", effort="high"))
    store.seats.occupy(front.seat, front.name, NOW)
    _seated(store, runtime, "old-slave", SLAVE)
    slave_seats.run(SLUG, store.config(SLUG), store, runtime, {}, NOW)
    assert runtime.killed == ["old-slave"] and started == [SLAVE]


@pytest.mark.feature("finished-seat-session-ended-before-start")
def test_a_reap_whose_reads_use_up_its_time_still_ends_finished_masters_and_slaves(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    now, listed = [0.0], reconciler.legacy_agents

    def slow(*args: Any) -> list[AgentRecord]:
        now[0] = 60.0
        return listed(*args)

    monkeypatch.setattr(reconciler, "legacy_agents", slow)
    runtime = FakeRuntime()
    _seated(store, runtime)
    _seated(store, runtime, "old-slave", SLAVE)
    _seated(store, runtime, "new-master", "master-2", state="working")
    actions = agent_steps._reap(SLUG, store, None, runtime, {}, NOW, Deadline(30.0, lambda: now[0]))
    assert sorted(runtime.killed) == [OLD, "old-slave"]
    assert {agent.name for agent in store.agents(SLUG)} == {"new-master"}
    assert actions[-1] == "reap stopped at the pass deadline, 1 of 1 agents left for the next pass"


@pytest.mark.feature("finished-seat-session-ended-before-start")
def test_a_reap_judges_a_finished_master_it_cannot_end_once(store: RedisStore) -> None:
    runtime = FakeRuntime()
    _seated(store, runtime)
    runtime.stuck.add(OLD)
    actions = agent_steps._reap(SLUG, store, None, runtime, {}, NOW)
    assert actions == [f"could not retire {OLD}, retrying next tick"]
    assert [row["ticks"] for row in retire_watch.rows(store, SLUG)] == [1]
