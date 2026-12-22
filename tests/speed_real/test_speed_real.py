import collections
import json
import os
import statistics
import time
import warnings
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from pathlib import Path
from typing import Any

import pytest
import redis as redis_py

from scripts.events.config import BusConfig
from scripts.events.factory import open_bus
from scripts.hive import write_stop
from scripts.inbox import record_sweep, records_move
from scripts.inbox.record_client import ON_RECORDS, StoreClient
from scripts.inbox.record_layout import head_of
from scripts.inbox.record_store import Answering, RecordStore
from scripts.inbox.record_sweep import Sweeper
from scripts.inbox.records import key_of
from scripts.inbox.store import CLOSED_LIFE_S, ENDING, InboxStore, now_ms
from scripts.swarm.keyspace import ROOT
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from tests.events.nats_server import cluster

CLOSED, OPEN, BIGGEST, ADDRESSES = 5_377, 828, 2_100, 7_000
SETTLED = 62_000
SEATS, NAMES = 175, 63_800
SLUG, FRONT = "sw", "master@sw"
DAY_MS = 86_400_000
FENCES, BIG = 88_823, f"{ROOT}:big"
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
        found = Answering(bus, "swarm-records", "swarm-login-records")
        found.provision(replicas=3)
        yield found
        bus.close()


@pytest.fixture(autouse=True)
def told() -> Iterator[None]:
    yield
    Path("speed.txt").write_text("\n".join(notes) + "\n")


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
            pipe.set(f"{ROOT}:seat-of:agent-name-{number}", f"eng-{number % SEATS}@sw")
            pipe.set(f"{ROOT}:seat-of:agent-name-{number}:exit", json.dumps({"at": 1, "seat": "x"}))
        pipe.execute()
    for start in range(0, FENCES, 5000):
        redis.hset(BIG, mapping={f"row-{number}": "x" * 950 for number in range(start, min(start + 5000, FENCES))})
    for number in range(SEATS):
        redis.set(f"{ROOT}:few:{number}", "x")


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
        measure("scan the seat holders", trips, lambda: [*redis.scan_iter(f"{ROOT}:seat-of:*")], 3),
        *(measure(f"read {number} keys at once", trips, partial(redis.mget, names_[:number]), 30) for number in SIZES),
        measure(f"list {SEATS} keys", trips, lambda: [*redis.scan_iter(f"{ROOT}:few:*")]),
        measure(f"read a hash of {FENCES} rows whole", trips, lambda: redis.hgetall(BIG), 3),
        measure("change one row of it", trips, lambda: redis.hset(BIG, "row-7", "y" * 950)),
    ]


SIZES = (1, 2, 10, 50, 100, 500)
names_ = [f"{ROOT}:seat-of:agent-name-{number}" for number in range(500)]


def listener(client: StoreClient, trips: Trips) -> str:
    """What a listener that waits costs a second."""
    heard = client.pubsub()
    heard.subscribe("agentihooks:wake")
    while heard.get_message(timeout=0.2) is not None:
        pass
    begun_at, begun = trips.count, time.monotonic()
    heard.get_message(timeout=20)
    return f"a waiting listener: {(trips.count - begun_at) / (time.monotonic() - begun):.2f} reads a second"


def listings(url: str, readers: int) -> str:
    """Listings of a few keys as fast as readers can, and the most consumers the stream held meanwhile."""
    buses = [open_bus(BusConfig(backend="nats", url=url)) for _ in range(readers)]
    stop, wrong = time.monotonic() + 12, collections.Counter[str]()

    def read(bus: Any) -> int:
        records, made = Answering(bus, "swarm-records", "swarm-login-records"), 0
        client = StoreClient(None, lambda: records)
        while time.monotonic() < stop:
            try:
                assert len(client.keys(f"{ROOT}:few:*")) == SEATS
                made += 1
            except Exception as error:
                wrong[f"{type(error).__name__}: {error}"[:90]] += 1
        return made

    most = 0
    with ThreadPoolExecutor(readers) as pool:
        running = [pool.submit(read, bus) for bus in buses]
        while time.monotonic() < stop:
            info = buses[0]._loop.run(buses[0]._js.stream_info("KV_swarm-records"))
            most = max(most, info.state.consumer_count)
            time.sleep(0.25)
        made = sum(each.result() for each in running)
    for bus in buses:
        bus.close()
    return f"listings by {readers}: {made / 12:.0f} a second, {most} consumers at most, failed {dict(wrong)}"


def steps(records: Answering, client: StoreClient) -> list[str]:
    """What each request costs, and what a message costs with and without the leader's number beside every read."""
    prefix, few = records._prefix, [head_of(name) for name in names_[:2]]
    store, names = InboxStore(client, session_id="s1"), iter(range(10**6))

    async def none() -> int:
        return 0

    def send() -> Any:
        return store.send("swarm", f"late-{next(names)}", "x" * 600)

    def write() -> None:
        records.run(lambda step: step.put(key_of("one", str(next(names))), b"x"))

    acts: dict[str, Callable[[], Any]] = {
        "the leader's number, bucket of 150,000 records": lambda: records._run(records._newest()),
        "the leader's number, empty bucket": lambda: records.logins._run(records.logins._newest()),
        "2 records in one answer": lambda: records._run(records._together([prefix + key for key in few])),
        "2 records read whole": lambda: records.many(few),
        "1 record from the leader": lambda: records.many(few[:1]),
        "a step that writes 1 record": write,
        "send one message": send,
    }
    found = {label: measure(label, Trips(), act, 60)[1] for label, act in acts.items()}
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(records, "_newest", none)
        for label in ("2 records read whole", "send one message"):
            found[f"{label}, without the leader's number"] = measure(label, Trips(), acts[label], 60)[1]
    found["send one message, again"] = measure("", Trips(), send, 60)[1]
    return [f"step: {label:60} {took:8.2f} ms" for label, took in found.items()]


def test_the_inbox_paths_on_both_sides(redis: Any, records: Answering) -> None:
    fill(redis)
    redis.set("warm", 1)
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
    begun = time.perf_counter()
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(write_stop, "unknown", lambda redis: [])
        moved = records_move.move(redis, records, ON_RECORDS, settle_s=0)
    notes.append(f"move {moved}, whole {time.perf_counter() - begun:.1f} s, {redis.dbsize()} keys on Redis")
    client = StoreClient(None, lambda: records)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(Answering, "_run", on_nats.around(Answering._run))
        after = paths(client, on_nats)
        notes.append(listener(client, on_nats))
    notes.extend(
        f"{label:58} redis {one:9.2f} ms {trips:7.1f} trips | nats {two:9.2f} ms {asked:7.1f} trips | x{two / max(one, 0.001):.1f}"
        for (label, one, trips), (_, two, asked) in zip(before, after)
    )
    notes.extend(steps(records, client))
    url = records.bus._nc.connected_url.geturl()
    notes.extend(listings(url, readers) for readers in (1, 4, 12))
    client.hset(BIG, "row-8", "z")
    RecordStore(records).transact([("delete", (BIG,), {})])
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(record_sweep, "UNNAMED_MS", -1)
        sweeper = Sweeper(records)
        for _ in range(3):
            begun = time.perf_counter()
            notes.append(f"{sweeper.sweep()} in {time.perf_counter() - begun:.1f} s")
    warnings.warn("done", stacklevel=1)
