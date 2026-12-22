import json
import os
import statistics
import time
import warnings
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
import redis as redis_py

from scripts.events.config import BusConfig
from scripts.events.factory import open_bus
from scripts.inbox import records_move
from scripts.inbox.record_client import ON_RECORDS, StoreClient
from scripts.inbox.record_store import Answering, sweep
from scripts.inbox.store import CLOSED_LIFE_S, ENDING, InboxStore, now_ms
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from tests.events.nats_server import cluster

CLOSED, OPEN, BIGGEST, ADDRESSES = 5_377, 828, 2_100, 7_000
SETTLED = 62_000
SEATS, NAMES = 175, 63_800
SLUG, FRONT = "sw", "master@sw"
DAY_MS = 86_400_000
notes: list[str] = []


@pytest.fixture(scope="module")
def redis() -> Any:
    client = redis_py.Redis.from_url(os.environ["AGENTIHOOKS_EVENTS_SMOKE_REDIS_URL"], decode_responses=True)
    client.flushdb()
    return client


@pytest.fixture(scope="module")
def records(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Answering]:
    with cluster(tmp_path_factory.mktemp("speed")) as urls:
        bus = open_bus(BusConfig(backend="nats", url=urls[0]))
        found = Answering(bus, "swarm-records")
        found.provision(replicas=3)
        yield found
        bus.close()


def fill(redis: Any) -> None:
    """The inbox as it is once slice 1's lives have ended: a week of closed messages and the open ones."""
    swarm, store, now = RedisStore(redis), InboxStore(redis), now_ms()
    swarm.create(SwarmConfig(SLUG, "/repo", max_eng=1, max_ci=1))
    for number in (1, 2):
        seat = FRONT if number == 1 else f"master-{number}@{SLUG}"
        name = f"sw-master-{number}"
        swarm.put_agent(SLUG, AgentRecord(name, "master", "master", seat=seat, state="working"))
        swarm.seats.occupy(seat, name, at=1)
    for start in range(0, CLOSED + OPEN, 1000):
        with redis.pipeline(transaction=False) as pipe:
            for number in range(start, min(start + 1000, CLOSED + OPEN)):
                item_id = f"i{number:011d}"
                address = "eng-1@big" if number < BIGGEST or number % 8 == 0 else f"eng-{number % ADDRESSES}@sw"
                is_open, at = number >= CLOSED, now - DAY_MS + number
                fields = {"id": item_id, "sender": "swarm", "address": address, "text": "x" * 600, "created_at": at}
                fields |= {"state": "pending" if is_open else "done", "updated_at": at, "reason": "", "ref": ""}
                fields |= {"sequence": number, "fyi": "False", "task": ""}
                steps = [json.dumps({"state": state, "by": "swarm", "reason": "", "at": at}) for state in "abc"]
                pipe.hset(store.key("item", item_id), mapping=fields)
                pipe.rpush(store.key("history", item_id), *steps)
                pipe.zadd(store.key("address", address), {item_id: at})
                if is_open:
                    for index in ("open", "pending"):
                        pipe.zadd(store.key(index, address), {item_id: at})
                    pipe.sadd(store.key("waiting"), address)
                else:
                    pipe.expire(store.key("item", item_id), CLOSED_LIFE_S - 5000)
                    pipe.expire(store.key("history", item_id), CLOSED_LIFE_S - 5000)
                    pipe.zadd(store.key(ENDING), {f"{item_id}\n{address}": at + CLOSED_LIFE_S * 1000})
            pipe.execute()
    everyone = [f"agent-name-{number}" for number in range(SETTLED)]
    for shared in ("exits-settled", "open-indexed", "indexed"):
        redis.sadd(store.key(shared), *everyone)
    addresses = {"eng-1@big", *(f"eng-{number}@sw" for number in range(ADDRESSES))}
    redis.sadd(store.key("open-indexed"), *addresses)
    redis.sadd(store.key("indexed"), *addresses)
    redis.set(store.key("delivered:built"), 1)
    redis.set(store.key("waiting:built"), 1)
    with redis.pipeline(transaction=False) as pipe:
        for address in addresses:
            pipe.set(store.key("open-size", address), redis.zcard(store.key("open", address)))
        pipe.execute()
    with redis.pipeline(transaction=False) as pipe:
        for number in range(NAMES):
            pipe.set(f"{records_move.ROOT}:seat-of:agent-name-{number}", f"eng-{number % SEATS}@sw")
            pipe.set(f"{records_move.ROOT}:seat-of:agent-name-{number}:exit", json.dumps({"at": 1, "seat": "x"}))
        pipe.execute()


class Trips:
    """Counts the times a side is asked and waited for."""

    def __init__(self) -> None:
        self.count = 0

    def around(self, call: Callable[..., Any]) -> Callable[..., Any]:
        def counted(*args: Any, **kwargs: Any) -> Any:
            self.count += 1
            return call(*args, **kwargs)

        return counted


def measure(label: str, trips: Trips, act: Callable[[], Any], times: int = 15) -> tuple[str, float, float]:
    took: list[float] = []
    begun_at = trips.count
    for _ in range(times):
        begun = time.perf_counter()
        act()
        took.append((time.perf_counter() - begun) * 1000)
    return f"{label} (slowest {max(took):.0f} ms)", statistics.median(took), (trips.count - begun_at) / times


def paths(redis: Any, trips: Trips) -> list[tuple[str, float, float]]:
    store = InboxStore(redis, session_id="s1")
    names = iter(range(10**6))
    waiting = [(store.send("a", f"w-{number}", "x" * 600).id, f"w-{number}") for number in range(20)]
    open_ones = [*waiting]

    def deliver() -> None:
        item, name = waiting.pop()
        store.deliver(item, name)

    def close() -> None:
        item, name = open_ones.pop()
        store.close(item, name, "done", "it is merged")

    return [
        measure("list the largest mailbox", trips, lambda: store.inbox("eng-1@big"), 5),
        measure("its open messages", trips, lambda: store.open_items("eng-1@big"), 5),
        measure("pending mail of a master", trips, lambda: store.pending_mail("sw-master-1")),
        measure("send one message", trips, lambda: store.send("swarm", f"new-{next(names)}", "x" * 600)),
        measure("deliver one message", trips, deliver),
        measure("close one message", trips, close),
        measure("send and claim through the pool", trips, lambda: store.send("swarm", FRONT, "x" * 600)),
        measure("tick: redelivery pass", trips, lambda: store.redeliver(now_ms(), 300_000), 5),
        measure("tick: pool pass", trips, store.pool.distribute_all, 5),
        measure("tick: settled exits", trips, store.settled_exits, 5),
        measure("tick: every pending message", trips, store.pending, 3),
        measure("scan the seat holders", trips, lambda: [*redis.scan_iter(f"{records_move.ROOT}:seat-of:*")], 3),
    ]


def test_the_inbox_paths_on_both_sides(redis: Any, records: Answering) -> None:
    fill(redis)
    redis.set("warm", 1)
    begun = time.perf_counter()
    moved = records_move.move(redis, records, ON_RECORDS, settle_s=0)
    notes.append(f"move {moved}, whole {time.perf_counter() - begun:.1f} s, {redis.dbsize()} keys on Redis")
    on_redis, on_nats = Trips(), Trips()
    with pytest.MonkeyPatch.context() as patch:
        pipeline = redis_py.client.Pipeline
        for owner, name in (
            (redis_py.Redis, "execute_command"),
            (pipeline, "immediate_execute_command"),
            (pipeline, "execute"),
        ):
            patch.setattr(owner, name, on_redis.around(getattr(owner, name)))
        before = paths(redis, on_redis)
    client = StoreClient(None, lambda: records)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(Answering, "_run", on_nats.around(Answering._run))
        after = paths(client, on_nats)
    lines = [
        f"{label:58} redis {one:9.2f} ms {trips:7.1f} trips | nats {two:9.2f} ms {asked:7.1f} trips | x{two / max(one, 0.001):.1f}"
        for (label, one, trips), (_, two, asked) in zip(before, after)
    ]
    begun = time.perf_counter()
    notes.append(f"sweep dropped {sweep(records)} in {time.perf_counter() - begun:.1f} s")
    Path("speed.txt").write_text("\n".join([*lines, *notes]) + "\n")
    warnings.warn("done", stacklevel=1)
