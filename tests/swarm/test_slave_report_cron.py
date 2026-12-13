from dataclasses import replace
from types import SimpleNamespace

import pytest

from scripts.events.redis_state import RedisStateStore
from scripts.scheduler.core import Scheduler
from scripts.swarm import seat_crons
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from scripts.swarm.tick import Placed
from scripts.swarm_v2 import slave_seats

SLUG = "slave-report-proof"


@pytest.fixture
def scheduled_swarm(monkeypatch: pytest.MonkeyPatch) -> tuple[RedisStore, Scheduler]:
    import fakeredis

    redis = fakeredis.FakeRedis(decode_responses=True)
    store = RedisStore(redis)
    store.create(SwarmConfig(SLUG, "/repo", max_eng=1, max_ci=1))
    on = Scheduler(RedisStateStore(redis, "scheduler"), machine="proof")
    monkeypatch.setattr(seat_crons, "scheduler", lambda: on)
    monkeypatch.setattr(seat_crons, "swarms", lambda: store)
    return store, on


def _master(store: RedisStore, bare: str) -> AgentRecord:
    record = AgentRecord(
        f"proof-{bare}",
        "master",
        bare,
        seat=f"{bare}@{SLUG}",
        harness="claude",
        model="opus",
        account="proof-account",
        effort="high",
        state="working",
    )
    store.put_agent(SLUG, record)
    store.seats.occupy(record.seat, record.name, at=1)
    return record


def _runtime(store: RedisStore) -> SimpleNamespace:
    return SimpleNamespace(
        live_names=lambda: {agent.name for agent in store.agents(SLUG) if agent.state == "working"},
        has_capacity=lambda config: True,
        spawn=lambda config, lane, name, task: Placed(
            "local:proof", "claude", account="proof-account", model="opus", effort="high"
        ),
        retire=lambda agent, homes: True,
    )


@pytest.mark.feature("slave-report-cron")
def test_controller_placement_creates_one_slave_report_cron(scheduled_swarm: tuple[RedisStore, Scheduler]) -> None:
    store, on = scheduled_swarm
    master = _master(store, "master")

    message, failed = slave_seats._place(SLUG, store.config(SLUG), store, _runtime(store), "slave", master, 777)

    assert message.startswith("spawned slave ")
    assert not failed
    reports = seat_crons.aimed(on, f"slave@{SLUG}")
    assert len(reports) == 1
    assert reports[0]["expression"] == "9,39 * * * *"
    assert reports[0]["payload"] == seat_crons.SLAVE_REPORT.prompt.format(master=master.seat)


@pytest.mark.feature("slave-report-cron")
@pytest.mark.parametrize("master_bare", ["master", "master-2"])
def test_controller_recovers_an_existing_slave_report_once(
    scheduled_swarm: tuple[RedisStore, Scheduler],
    master_bare: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from scripts.scheduler import commands

    store, on = scheduled_swarm
    master = _master(store, master_bare)
    slave_bare = slave_seats.slave_of(master_bare)
    slave = AgentRecord("proof-slave", "slave", slave_bare, seat=f"{slave_bare}@{SLUG}", state="working")
    store.put_agent(SLUG, slave)
    store.seats.occupy(slave.seat, slave.name, at=1)
    assert seat_crons.aimed(on, slave.seat) == []

    def unavailable() -> Scheduler:
        raise commands.CommandError("scheduler offline")

    monkeypatch.setattr(seat_crons, "scheduler", unavailable)
    assert slave_seats.run(SLUG, store.config(SLUG), store, _runtime(store), {}, 666) == []
    assert capsys.readouterr().err == (
        f"warning: the master seat crons of {SLUG} were not ensured: scheduler offline\n"
    )
    assert seat_crons.aimed(on, slave.seat) == []
    monkeypatch.setattr(seat_crons, "scheduler", lambda: on)

    assert slave_seats.run(SLUG, store.config(SLUG), store, _runtime(store), {}, 777) == []

    reports = seat_crons.aimed(on, slave.seat)
    assert len(reports) == 1
    assert reports[0]["expression"] == "9,39 * * * *"
    assert reports[0]["payload"] == seat_crons.SLAVE_REPORT.prompt.format(master=master.seat)
    first = reports[0]["id"], reports[0]["due"]

    assert slave_seats.run(SLUG, store.config(SLUG), store, _runtime(store), {}, 888) == []

    repeated = seat_crons.aimed(on, slave.seat)
    assert len(repeated) == 1
    assert (repeated[0]["id"], repeated[0]["due"]) == first
    assert {agent.name for agent in store.agents(SLUG)} == {master.name, slave.name}


@pytest.mark.feature("slave-report-cron")
def test_controller_retirement_removes_slave_report_cron(scheduled_swarm: tuple[RedisStore, Scheduler]) -> None:
    store, on = scheduled_swarm
    master = _master(store, "master")
    slave_seats._place(SLUG, store.config(SLUG), store, _runtime(store), "slave", master, 777)
    assert len(seat_crons.aimed(on, f"slave@{SLUG}")) == 1
    store.put_agent(SLUG, replace(master, state="finished"))
    [slave] = [agent for agent in store.agents(SLUG) if agent.lane == "slave"]
    store.put_agent(SLUG, replace(slave, state="stopped"))

    actions = slave_seats.run(SLUG, store.config(SLUG), store, _runtime(store), {}, 888)

    assert len(actions) == 1
    assert actions[0].startswith("retired orphaned slave ")
    assert seat_crons.aimed(on, f"slave@{SLUG}") == []
    assert all(agent.lane != "slave" for agent in store.agents(SLUG))
