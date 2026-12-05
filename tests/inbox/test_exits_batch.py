from collections.abc import Callable
from typing import Any

import fakeredis
import pytest

from scripts.hive import auth, scope
from scripts.inbox import exits
from scripts.inbox.store import InboxStore
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig


@pytest.fixture
def fleet(monkeypatch: pytest.MonkeyPatch) -> tuple[Any, RedisStore, InboxStore]:
    monkeypatch.setattr(scope, "member", lambda: "")
    redis = fakeredis.FakeRedis(decode_responses=True)
    store = RedisStore(redis)
    store.create(SwarmConfig("sw", "/repo", 50, 0))
    redis.hset(f"{auth.PREFIX}:member:m1", mapping={"name": "m1", "ledger": "digest"})
    redis.sadd(auth.INDEX, "m1")
    return redis, store, InboxStore(redis)


def occupy(store: RedisStore, number: int, hive: str = "m1", previous_execution_id: str = "") -> str:
    name = store.next_name("sw", "eng")
    seat = f"eng-{number}@sw"
    store.start_execution("sw", AgentRecord(name, "eng", f"t{number}", seat=seat, hive=hive), previous_execution_id)
    store.seats.occupy(seat, name, number)
    return name


@pytest.mark.feature("exits-sweep-batch-home")
@pytest.mark.parametrize("projection", ["m1", "missing", "outside", "disabled"])
def test_scalar_home_fallbacks_preserve_the_current_routing(
    fleet: tuple[Any, RedisStore, InboxStore], monkeypatch: pytest.MonkeyPatch, projection: str
) -> None:
    redis, store, inbox = fleet
    name = occupy(store, 1)
    store.names.alias("old-worker", name)
    if projection == "missing":
        redis.hdel(store.key("sw", "hosts"), name)
    elif projection == "disabled":
        monkeypatch.setenv("SWARM_HOST_PROJECTION_ENABLED", "false")
    else:
        redis.hset(store.key("sw", "hosts"), name, projection)
    expected = "" if projection == "outside" else "m1"
    assert inbox.home(name) == expected
    assert inbox.home("old-worker") == expected
    assert inbox.home("eng-1@sw") == expected
    assert inbox.home("eng-9@sw") == ""
    assert inbox.home("unknown") == ""


@pytest.mark.feature("exits-sweep-batch-home")
@pytest.mark.parametrize("projection", ["m1", "missing", "outside", "disabled"])
def test_batch_homes_and_occupants_match_scalar_reads(
    fleet: tuple[Any, RedisStore, InboxStore], monkeypatch: pytest.MonkeyPatch, projection: str
) -> None:
    redis, store, inbox = fleet
    name = occupy(store, 1)
    store.names.alias("old-worker", name)
    if projection == "missing":
        redis.hdel(store.key("sw", "hosts"), name)
    elif projection == "disabled":
        monkeypatch.setenv("SWARM_HOST_PROJECTION_ENABLED", "false")
    else:
        redis.hset(store.key("sw", "hosts"), name, projection)
    addresses = [name, "old-worker", "eng-1@sw", "eng-9@sw", "unknown"]
    expected = {address: inbox.home(address) for address in addresses}
    assert getattr(inbox, "homes")(addresses) == expected
    seats = ["eng-1@sw", "eng-9@sw"]
    assert getattr(store.seats, "occupants")(seats) == {seat: store.seats.occupant(seat) for seat in seats}


@pytest.mark.feature("exits-sweep-batch-home")
def test_batch_homes_without_joined_members_stay_on_the_controller(
    fleet: tuple[Any, RedisStore, InboxStore], monkeypatch: pytest.MonkeyPatch
) -> None:
    redis, store, inbox = fleet
    name = occupy(store, 1)
    monkeypatch.setattr(scope, "joined", lambda client: [])
    assert getattr(inbox, "homes")([name, "eng-1@sw", "unknown"]) == dict.fromkeys([name, "eng-1@sw", "unknown"], "")
    assert getattr(inbox, "homes")([]) == {}
    assert getattr(store.seats, "occupants")([]) == {}


def count_trips(redis: Any, patch: pytest.MonkeyPatch) -> list[str]:
    trips: list[str] = []
    command, pipeline = redis.execute_command, redis.pipeline

    def counted_command(*args: Any, **kwargs: Any) -> Any:
        trips.append(str(args[0]))
        return command(*args, **kwargs)

    def counted_pipeline(**kwargs: Any) -> Any:
        pipe = pipeline(**kwargs)
        execute = pipe.execute

        def counted_execute(*args: Any, **kwargs: Any) -> Any:
            trips.append("pipeline")
            return execute(*args, **kwargs)

        pipe.execute = counted_execute
        return pipe

    patch.setattr(redis, "execute_command", counted_command)
    patch.setattr(redis, "pipeline", counted_pipeline)
    return trips


@pytest.mark.feature("exits-sweep-batch-home")
def test_quiet_sweep_round_trips_do_not_grow_with_live_agents(monkeypatch: pytest.MonkeyPatch) -> None:
    totals = []
    breakdown = []
    for count in (1, 42):
        redis = fakeredis.FakeRedis(decode_responses=True)
        store, inbox = RedisStore(redis), InboxStore(redis)
        store.create(SwarmConfig("sw", "/repo", 50, 0))
        redis.hset(f"{auth.PREFIX}:member:m1", mapping={"name": "m1", "ledger": "digest"})
        redis.sadd(auth.INDEX, "m1")
        for number in range(1, count + 1):
            occupy(store, number)
        exits.sweep(inbox, "sw", store, dict)
        with monkeypatch.context() as patch:
            trips = count_trips(redis, patch)
            assert exits.sweep(inbox, "sw", store, dict) == []
        totals.append(len(trips))
        breakdown.append(trips)
    assert totals[0] == totals[1], (totals, breakdown)
    assert totals[1] <= 15, (totals, breakdown)


@pytest.mark.feature("exits-sweep-batch-home")
def test_sweep_reads_agents_once_across_worlds_and_task_settlement(
    fleet: tuple[Any, RedisStore, InboxStore], monkeypatch: pytest.MonkeyPatch
) -> None:
    redis, store, inbox = fleet
    gone = occupy(store, 1)
    item = inbox.send("sender", gone, "work", task="old")
    previous = next(agent.execution_id for agent in store.agents("sw") if agent.name == gone)
    store.drop_agent("sw", gone)
    occupy(store, 1, previous_execution_id=previous)
    agents = RedisStore.agents
    reads = []

    def counted(client: RedisStore, slug: str) -> list[AgentRecord]:
        reads.append(slug)
        return agents(client, slug)

    monkeypatch.setattr(RedisStore, "agents", counted)
    exits.sweep(inbox, "sw", store, dict)
    assert reads == ["sw"]
    assert inbox.get(item.id).state == "cancelled"


@pytest.mark.feature("exits-sweep-batch-home")
def test_forwarded_mail_crosses_quiet_gone_successors_in_one_sweep(
    fleet: tuple[Any, RedisStore, InboxStore], monkeypatch: pytest.MonkeyPatch
) -> None:
    redis, store, inbox = fleet
    masters = [store.next_name("sw", "master") for _ in range(4)]
    for number, name in enumerate(masters, 1):
        store.seats.occupy("master@sw", name, number)
    store.put_agent("sw", AgentRecord(masters[-1], "master", "master", seat="master@sw"))
    exits.sweep(inbox, "sw", store, dict)
    for name in masters[:-1]:
        inbox.seats.record_exit(name, "master@sw", "handed off")
    redis.srem(inbox.key("exits-settled"), *masters)
    item = inbox.send("sender", masters[0], "forward through every successor")
    settled: list[str] = []
    settle: Callable[..., Any] = exits.settle

    def counted(*args: Any, **kwargs: Any) -> Any:
        settled.append(args[1])
        return settle(*args, **kwargs)

    quiet_by_world: dict[str, int] = {}
    quiet = InboxStore.quiet

    def counted_quiet(box: InboxStore, addresses: list[str]) -> set[str]:
        if addresses and set(addresses) <= set(masters[:-1]):
            quiet_by_world[box.world] = quiet_by_world.get(box.world, 0) + 1
        return quiet(box, addresses)

    monkeypatch.setattr(InboxStore, "quiet", counted_quiet)
    monkeypatch.setattr(exits, "settle", counted)
    exits.sweep(inbox, "sw", store, dict)
    assert quiet_by_world == {"": 1, "m1": 1}
    assert inbox.get(item.id).address == masters[-1]
    assert set(settled) == set(masters[:-1])
    assert len(settled) == 3
