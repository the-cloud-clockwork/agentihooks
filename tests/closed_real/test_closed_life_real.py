import json
import os
import threading
import time
import warnings
from typing import Any

import pytest
import redis as redis_py

from scripts.inbox import closed_life
from scripts.inbox.store import CLOSED_LIFE_S, ENDING, InboxStore, now_ms

OLD, RECENT, OPEN = 165_851, 5_377, 828
BIGGEST = 57_659
ADDRESSES = 7_927
DAY_MS = 86_400_000


@pytest.fixture(scope="module")
def redis() -> Any:
    client = redis_py.Redis.from_url(os.environ["AGENTIHOOKS_EVENTS_SMOKE_REDIS_URL"], decode_responses=True)
    client.flushdb()
    return client


def _address(number: int) -> str:
    return "master@big" if number < BIGGEST else f"engineer@a1b2c3-{number % ADDRESSES}"


def _fill(redis: Any, store: InboxStore) -> None:
    """The inbox as counted on production: closed over 7 days ago, closed within 7 days, and open ones, some old."""
    now = now_ms()
    total, sizes = OLD + RECENT + OPEN, dict[str, int]()
    for start in range(0, total, 1000):
        with redis.pipeline(transaction=False) as pipe:
            for number in range(start, min(start + 1000, total)):
                item_id, address = f"i{number:011d}", _address(number)
                is_open = number >= OLD + RECENT
                at = now - (30 * DAY_MS if number < OLD or number % 2 else DAY_MS) + number
                fields = {"id": item_id, "sender": "swarm", "address": address, "text": "x" * 600, "created_at": at}
                fields |= {"state": "pending" if is_open else "done", "updated_at": at, "reason": "", "ref": ""}
                if OLD <= number < OLD + RECENT:
                    fields |= {"updated_at": now - DAY_MS}
                pipe.hset(store.key("item", item_id), mapping=fields | {"sequence": number, "fyi": "False", "task": ""})
                steps = [json.dumps({"state": state, "by": "swarm", "reason": "", "at": at}) for state in "abc"]
                pipe.rpush(store.key("history", item_id), *steps)
                pipe.zadd(store.key("address", address), {item_id: at})
                if is_open:
                    pipe.zadd(store.key("open", address), {item_id: at})
                    pipe.zadd(store.key("pending", address), {item_id: at})
                sizes[address] = sizes.get(address, 0) + 1
            pipe.execute()
    with redis.pipeline(transaction=False) as pipe:
        for address, size in sizes.items():
            pipe.set(store.key("open-size", address), size)
            pipe.sadd(store.key("open-indexed"), address)
            pipe.sadd(store.key("indexed"), address)
        pipe.execute()


def _indexes(redis: Any, store: InboxStore) -> dict[str, Any]:
    found: dict[str, Any] = {}
    for kind in ("address", "open", "pending"):
        for key in redis.scan_iter(match=store.key(kind, "*"), count=1000):
            found[key] = redis.zrange(key, 0, -1, withscores=True)
    return found


def _open_ids() -> list[str]:
    return [f"i{number:011d}" for number in range(OLD + RECENT, OLD + RECENT + OPEN)]


def _lives(redis: Any, store: InboxStore, ids: list[str]) -> set[int]:
    with redis.pipeline(transaction=False) as pipe:
        for item_id in ids:
            pipe.ttl(store.key("item", item_id))
            pipe.ttl(store.key("history", item_id))
        return set(pipe.execute())


class Pauses(threading.Thread):
    """The longest wait of one small read after another, on a connection of its own."""

    def __init__(self, url: str) -> None:
        super().__init__()
        self.client = redis_py.Redis.from_url(url)
        self.stopped, self.worst, self.reads = threading.Event(), 0.0, 0

    def run(self) -> None:
        while not self.stopped.is_set():
            begun = time.perf_counter()
            self.client.get("nothing")
            self.worst = max(self.worst, time.perf_counter() - begun)
            self.reads += 1

    def end(self) -> str:
        self.stopped.set()
        self.join()
        return f"longest pause {self.worst * 1000:.1f} ms over {self.reads} reads"


def test_the_one_time_command_at_production_size(redis: Any) -> None:
    url = os.environ["AGENTIHOOKS_EVENTS_SMOKE_REDIS_URL"]
    store, notes = InboxStore(redis), []
    _fill(redis, store)
    before = _indexes(redis, store)
    texts = {item_id: redis.hgetall(store.key("item", item_id)) for item_id in _open_ids()}

    begun = time.perf_counter()
    counted = closed_life.run(redis, False, now_ms())
    notes.append(f"count {counted} in {time.perf_counter() - begun:.1f} s")
    assert (counted[closed_life.OLD], counted[closed_life.RECENT], counted[closed_life.OPEN]) == (OLD, RECENT, OPEN)
    assert redis.zcard(store.key(ENDING)) == 0

    pauses, begun = Pauses(url), time.perf_counter()
    pauses.start()
    given = closed_life.run(redis, True, now_ms())
    notes.append(f"apply {given} in {time.perf_counter() - begun:.1f} s, {pauses.end()}")
    assert (given[closed_life.SET], given[closed_life.CHANGED]) == (OLD, 0)
    again = closed_life.run(redis, True, now_ms())
    notes.append(f"second apply {again}")
    assert (again[closed_life.OLD], again[closed_life.SET], again[closed_life.ENDS]) == (0, 0, OLD)

    assert _indexes(redis, store) == before
    assert {item_id: redis.hgetall(store.key("item", item_id)) for item_id in texts} == texts
    assert _lives(redis, store, _open_ids()) == {-1}
    lives = _lives(redis, store, [f"i{number:011d}" for number in range(0, OLD, 97)])
    assert CLOSED_LIFE_S - 600 < min(lives) <= max(lives) <= CLOSED_LIFE_S

    end = int(redis.time()[0] * 1000) + 15_000
    for start in range(0, OLD, 5000):
        with redis.pipeline(transaction=False) as pipe:
            for number in range(start, min(start + 5000, OLD)):
                pipe.pexpireat(store.key("item", f"i{number:011d}"), end)
                pipe.pexpireat(store.key("history", f"i{number:011d}"), end)
            pipe.execute()
    left = redis.dbsize()
    pauses = Pauses(url)
    pauses.start()
    while redis.time()[0] * 1000 < end:
        time.sleep(0.05)
    begun = time.perf_counter()
    while redis.dbsize() > left - 2 * OLD and time.perf_counter() - begun < 120:
        time.sleep(0.05)
    notes.append(f"{2 * OLD} keys ended together: gone in {time.perf_counter() - begun:.1f} s, {pauses.end()}")
    assert redis.dbsize() == left - 2 * OLD

    after, passes, worst = now_ms() + CLOSED_LIFE_S * 1000 + 600_000, 0, 0.0
    begun = time.perf_counter()
    while redis.zcard(store.key(ENDING)):
        one = time.perf_counter()
        store.redeliver(after, 300_000)
        worst, passes = max(worst, time.perf_counter() - one), passes + 1
    notes.append(f"swept in {passes} passes, {time.perf_counter() - begun:.1f} s, slowest pass {worst * 1000:.0f} ms")
    kept = {f"i{number:011d}" for number in range(OLD, OLD + RECENT + OPEN)}
    assert _indexes(redis, store) == {
        key: rows for key, found in before.items() if (rows := [row for row in found if row[0] in kept])
    }
    assert {item.id for item in store.inbox("master@big")} == {
        m for m, _ in before[store.key("address", "master@big")]
    } & kept
    warnings.warn("; ".join(notes), stacklevel=1)


def test_the_life_is_taken_off_again(redis: Any) -> None:
    redis.flushdb()
    store = InboxStore(redis)
    item = store.send("alice", "bob", "hi")
    store.close(item.id, "bob", "done", "it is merged")
    assert redis.persist(store.key("item", item.id)) and redis.persist(store.key("history", item.id))
    redis.delete(store.key(ENDING))
    assert _lives(redis, store, [item.id]) == {-1}
    assert closed_life.run(redis, False, now_ms())[closed_life.RECENT] == 1
