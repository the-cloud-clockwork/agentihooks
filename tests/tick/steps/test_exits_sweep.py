from typing import Any

import pytest

from scripts.hive import auth, scope
from scripts.inbox.store import InboxStore
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from scripts.tick.steps import observe

SEAT = "eng-1@sw"


@pytest.mark.feature("exits-sweep-batch-home")
def test_exits_sweep(monkeypatch: pytest.MonkeyPatch) -> None:
    import fakeredis

    monkeypatch.setattr(scope, "member", lambda: "")
    redis = fakeredis.FakeRedis(decode_responses=True)
    store, inbox = RedisStore(redis), InboxStore(redis)
    store.create(SwarmConfig("sw", "/repo", 1, 0))
    gone, live = (store.next_name("sw", "eng") for _ in range(2))
    store.seats.occupy(SEAT, gone, 1)
    item = inbox.send("sender", gone, "keep this work")
    store.put_agent("sw", AgentRecord(live, "eng", "t1", seat=SEAT))
    store.seats.occupy(SEAT, live, 2)
    ledger = object()

    def tasks(source: object, slug: str) -> dict[str, Any]:
        assert (source, slug) == (ledger, "sw")
        return {"tasks": [{"id": "t1", "claimed_by": gone, "state": "claimed"}]}

    monkeypatch.setattr(observe.tick, "pass_state", tasks)
    [step] = [step for step in observe.STEPS if step.name == "exits sweep"]
    assert step.feature == "exits-sweep-batch-home"
    assert observe.step_exits_sweep("sw", store, ledger) == []
    assert (inbox.get(item.id).address, inbox.get(item.id).state) == (SEAT, "pending")


def swept_trips(monkeypatch: pytest.MonkeyPatch, live: int, open_mail: bool) -> list[str]:
    """The Redis round trips of a sweep with no exit over that many live agents of one hive."""
    import fakeredis

    monkeypatch.setattr(scope, "member", lambda: "")
    monkeypatch.setattr(observe.tick, "pass_state", lambda ledger, slug: {"tasks": []})
    redis: Any = fakeredis.FakeRedis(decode_responses=True)
    store, inbox = RedisStore(redis), InboxStore(redis)
    store.create(SwarmConfig("sw", "/repo", 50, 0))
    redis.hset(f"{auth.PREFIX}:member:m1", mapping={"name": "m1", "ledger": "digest"})
    redis.sadd(auth.INDEX, "m1")
    for number in range(1, live + 1):
        name, seat = store.next_name("sw", "eng"), f"eng-{number}@sw"
        store.start_execution("sw", AgentRecord(name, "eng", f"t{number}", seat=seat, hive="m1"))
        store.seats.occupy(seat, name, number)
    if open_mail:
        inbox.home_store(SEAT).send("sender", SEAT, "keep this open")
    observe.step_exits_sweep("sw", store, None)
    trips: list[str] = []
    command, pipeline = redis.execute_command, redis.pipeline

    def counted(*args: Any, **kwargs: Any) -> Any:
        trips.append(str(args[0]))
        return command(*args, **kwargs)

    def counted_pipeline(*args: Any, **kwargs: Any) -> Any:
        pipe = pipeline(*args, **kwargs)
        execute = pipe.execute

        def executed(*args: Any, **kwargs: Any) -> Any:
            trips.append("pipeline")
            return execute(*args, **kwargs)

        pipe.execute = executed
        return pipe

    monkeypatch.setattr(redis, "execute_command", counted)
    monkeypatch.setattr(redis, "pipeline", counted_pipeline)
    with scope.one_pass():
        assert observe.step_exits_sweep("sw", store, None) == []
    assert trips
    return trips


@pytest.mark.feature("exits-sweep-batch-home")
def test_a_quiet_sweep_makes_at_most_fifteen_round_trips_for_any_number_of_agents(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    one, many = (swept_trips(monkeypatch, live, open_mail=False) for live in (1, 42))
    assert one == many
    assert len(many) <= 15, many


@pytest.mark.feature("exits-sweep-batch-home")
def test_a_sweep_with_open_seat_mail_makes_the_same_round_trips_for_any_number_of_agents(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    one, many = (swept_trips(monkeypatch, live, open_mail=True) for live in (1, 42))
    assert one == many
