from collections import Counter
from typing import Any

import fakeredis
import pytest

from scripts.inbox import exits
from scripts.inbox.seats import PREFIX as SEATS
from scripts.inbox.store import InboxStore
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig

pytestmark = pytest.mark.unit


@pytest.mark.feature("inbox-exits-bounded-discovery")
def test_historical_direct_and_taken_seat_mail_keep_their_settlement() -> None:
    redis = fakeredis.FakeRedis(decode_responses=True)
    store, inbox = RedisStore(redis), InboxStore(redis)
    store.create(SwarmConfig("sw", "/repo", 1, 0))
    old, successor, seat = "sw-eng-1", "sw-eng-2", "eng-1@sw"
    store.seats.occupy(seat, old, 1)
    pending = inbox.send("sender", old, "pending contract")
    read = inbox.send("sender", old, "read contract")
    inbox.read(read.id, old)
    closed = inbox.send("sender", old, "finished contract")
    inbox.close(closed.id, old, "done", "finished")
    closed_history = inbox.history(closed.id)
    taken = inbox.send("sender", seat, "old task contract", task="old-task")
    inbox.read(taken.id, old)
    store.put_agent("sw", AgentRecord(successor, "eng", "new-task", seat=seat))
    store.seats.occupy(seat, successor, taken.created_at + 1)

    exits.sweep(inbox, "sw", store, dict)

    assert [(inbox.get(item.id).address, inbox.get(item.id).state) for item in (pending, read)] == [
        (seat, "pending"),
        (seat, "pending"),
    ]
    assert inbox.get(taken.id).state == "cancelled"
    assert inbox.get(taken.id).reason == "cancelled: sw-eng-1 left its seat and task old-task before closing it"
    assert inbox.get(closed.id).state == "done"
    assert inbox.history(closed.id) == closed_history
    exits.sweep(inbox, "sw", store, dict)
    late = inbox.send("sender", old, "late contract")
    exits.sweep(inbox, "sw", store, dict)
    assert (inbox.get(late.id).address, inbox.get(late.id).state) == (seat, "pending")
    assert store.seats.exit_of(old)["seat"] == seat


def measured_sweep(redis: Any, store: RedisStore, inbox: InboxStore, monkeypatch: pytest.MonkeyPatch) -> dict[str, int]:
    commands: Counter[str] = Counter()
    direct = redis.execute_command
    pipeline_type = type(redis.pipeline())
    execute = pipeline_type.execute

    def record(args: tuple[Any, ...]) -> None:
        commands[str(args[0]).lower()] += 1
        if str(args[0]).lower() == "mget":
            commands["mget-arguments"] += len(args) - 1

    def counted(*args: Any, **kwargs: Any) -> Any:
        record(args)
        return direct(*args, **kwargs)

    def batched(pipe: Any, *args: Any, **kwargs: Any) -> Any:
        for command, _ in pipe.command_stack:
            record(command)
        return execute(pipe, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(redis, "execute_command", counted)
        patch.setattr(pipeline_type, "execute", batched)
        exits.sweep(inbox, "sw", store, dict)
    return dict(commands)


@pytest.mark.feature("inbox-exits-bounded-discovery")
def test_history_growth_does_not_expand_a_steady_sweep(monkeypatch: pytest.MonkeyPatch) -> None:
    redis = fakeredis.FakeRedis(decode_responses=True)
    store, inbox = RedisStore(redis), InboxStore(redis)
    store.create(SwarmConfig("sw", "/repo", 1, 0))
    store.seats.occupy("eng-1@sw", "sw-eng-1", 1)
    store.put_agent("sw", AgentRecord("sw-eng-1", "eng", "task", seat="eng-1@sw"))
    inbox.send("sender", "eng-1@sw", "live contract")
    exits.sweep(inbox, "sw", store, dict)
    exits.sweep(inbox, "sw", store, dict)
    before = measured_sweep(redis, store, inbox, monkeypatch)
    for index in range(1, 1001):
        store.next_name("sw", "eng")
        redis.set(f"{SEATS}-of:sw-ci-{index}", "ci-1@sw")
        redis.sadd(f"{SEATS}-legacy:sw", f"sw-ci-{index}")
    after = measured_sweep(redis, store, inbox, monkeypatch)
    print({"history": [0, 1000], "before": before, "after": after})
    assert after == before
