"""Throwaway: the 7 day set of 22 December at production size on a real Redis, ended sooner."""

import json
import os
import threading
import time
import warnings
from typing import Any

import pytest
import redis as redis_py

from scripts.events.redis_state import RedisStateStore
from scripts.hive import auth
from scripts.inbox import closed_life
from scripts.inbox.records_move import read_page
from scripts.inbox.store import CLOSED_LIFE_S, ENDING, Gone, InboxStore, now_ms
from scripts.swarm import unread_keys
from scripts.swarm.keyspace import ROOT
from scripts.swarm.sooner import Sooner

URL = os.environ["AGENTIHOOKS_EVENTS_SMOKE_REDIS_URL"]
OLD, AWAY, RECENT, RENEWED, OPEN = 159_985, 6_090, 4_594, 200, 910
WAKES, HISTORY, KEPT = 429_439, 131_140, 340_000
BIGGEST, ADDRESSES, DAY_MS = 55_721, 6_936, 86_400_000
FILL = """
for i = tonumber(ARGV[2]), tonumber(ARGV[3]) do
    if ARGV[1] == 'list' then redis.call('RPUSH', KEYS[1] .. i, ARGV[4]) else redis.call('SET', KEYS[1] .. i, ARGV[4]) end
end
"""


def _plain(redis: Any, kind: str, key: str, count: int, size: int) -> None:
    for start in range(0, count, 20_000):
        redis.eval(FILL, 1, key, kind, start, min(start + 20_000, count) - 1, "x" * size)


def _messages(redis: Any, store: InboxStore, tag: str, count: int, state: str, age_ms: int) -> None:
    now, sizes = now_ms(), dict[str, int]()
    for start in range(0, count, 1000):
        with redis.pipeline(transaction=False) as pipe:
            for number in range(start, min(start + 1000, count)):
                item_id = f"{tag}{number:010d}"
                address = "master@big" if number < BIGGEST else f"engineer@a1b2c3-{number % ADDRESSES}"
                at = now - age_ms + number
                fields = {"id": item_id, "sender": "swarm", "address": address, "text": "x" * 600, "created_at": at}
                fields |= {"state": state, "updated_at": at, "reason": "", "ref": "", "sequence": number}
                pipe.hset(store.key("item", item_id), mapping=fields | {"fyi": "False", "task": ""})
                steps = [json.dumps({"state": step, "by": "swarm", "reason": "", "at": at}) for step in "abc"]
                pipe.rpush(store.key("history", item_id), *steps)
                pipe.zadd(store.key("address", address), {item_id: at})
                if number % 400 == 0:
                    pipe.set(store.key("entry", item_id), "tasks/t-1")
                if state == "pending":
                    pipe.zadd(store.key("open", address), {item_id: at})
                    pipe.zadd(store.key("pending", address), {item_id: at})
                sizes[address] = sizes.get(address, 0) + 1
            pipe.execute()
    with redis.pipeline(transaction=False) as pipe:
        for address, size in sizes.items():
            pipe.incrby(store.key("open-size", address), size)
            pipe.sadd(store.key("open-indexed"), address)
            pipe.sadd(store.key("indexed"), address)
        pipe.execute()


def _digests(redis: Any) -> dict[str, tuple[str, int]]:
    """Every key's kind and value, in an order that does not depend on how Redis holds it, and its end."""
    found: dict[str, tuple[str, int]] = {}
    cursor = 0
    while True:
        cursor, page = redis.scan(cursor, count=2000)
        for start in range(0, len(page), 500):
            found |= {key: kept.mark() for key, kept in read_page(redis, page[start : start + 500]).items()}
        if cursor == 0:
            return found


class Pauses(threading.Thread):
    def __init__(self) -> None:
        super().__init__()
        self.client, self.stopped, self.worst = redis_py.Redis.from_url(URL), threading.Event(), 0.0

    def run(self) -> None:
        while not self.stopped.is_set():
            begun = time.perf_counter()
            self.client.get("nothing")
            self.worst = max(self.worst, time.perf_counter() - begun)

    def __enter__(self) -> "Pauses":
        self.start()
        return self

    def __exit__(self, *_: object) -> None:
        self.stopped.set()
        self.join()


@pytest.mark.timeout(1300)
def test_the_marked_set_alone_ends_sooner() -> None:
    redis: Any = redis_py.Redis.from_url(URL, decode_responses=True)
    raw: Any = redis_py.Redis.from_url(URL)
    redis.flushdb()
    notes: list[str] = []
    redis.hset(f"{auth.PREFIX}:member:m1", mapping={"name": "m1", "ledger": "digest"})
    redis.sadd(auth.INDEX, "m1")
    central, member = InboxStore(redis, world=""), InboxStore(redis, world="m1")
    wakes, history = f"{ROOT}:hive:068ce20686954481:scheduler:vm:wake:", f"{ROOT}:swarm:state:names:history:"
    _plain(redis, "list", wakes, WAKES, 60)
    _plain(redis, "list", history, HISTORY, 400)
    _plain(redis, "string", f"{ROOT}:seat-of:engineer@a1b2c3-", KEPT, 40)
    redis.hset(f"{ROOT}:swarm:state:fencing:current", "rig", "{}")
    RedisStateStore(redis, "scheduler").create(f"{ROOT}.scheduler.hub-1.entries", b'{"entries": {}}')
    _messages(redis, central, "o", OLD, "done", 30 * DAY_MS)
    _messages(redis, central, "n", RENEWED, "done", 30 * DAY_MS)
    _messages(redis, member, "w", AWAY, "done", 30 * DAY_MS)

    filled = first = now_ms()
    assert sum(count.given for count in unread_keys.run(redis, list(unread_keys.FAMILIES), True).values()) == (
        WAKES + HISTORY
    )
    assert closed_life.run(redis, True, now_ms())[closed_life.SET] == OLD + AWAY + RENEWED
    last = now_ms() + 1

    _messages(redis, central, "r", RECENT, "done", DAY_MS)
    _messages(redis, central, "p", OPEN, "pending", 30 * DAY_MS)
    time.sleep(1.5)
    for number in range(RENEWED):
        central.renew(f"n{number:010d}")
    with redis.pipeline(transaction=False) as pipe:
        for number in range(0, RECENT, 2):
            for kind in ("item", "history", "entry"):
                pipe.expire(central.key(kind, f"r{number:010d}"), CLOSED_LIFE_S)
        pipe.execute()
    notes.append(f"filled in {now_ms() - filled} ms")
    before = _digests(redis)
    notes.append(f"{len(before)} keys, {redis.info('memory')['used_memory_human']}")

    given = Sooner(first, last, 120)
    counted = closed_life.run(redis, False, now_ms(), sooner=given)
    assert counted[closed_life.MARKED] == OLD + AWAY
    assert sum(c.given for c in unread_keys.run(redis, list(unread_keys.FAMILIES), False, given).values()) == (
        WAKES + HISTORY
    )
    now_there = _digests(redis)
    changed = [key for key in before.keys() | now_there.keys() if before.get(key) != now_there.get(key)]
    assert not changed[:5]

    begun = time.perf_counter()
    with Pauses() as pauses:
        ended = unread_keys.run(redis, list(unread_keys.FAMILIES), True, given)
    assert sum(count.given for count in ended.values()) == WAKES + HISTORY
    notes.append(f"unread apply {time.perf_counter() - begun:.1f} s, longest pause {pauses.worst * 1000:.0f} ms")
    begun = time.perf_counter()
    with Pauses() as pauses:
        done = closed_life.run(redis, True, now_ms(), sooner=given)
    assert (done[closed_life.SOONER], done[closed_life.CHANGED]) == (OLD + AWAY, 0)
    notes.append(f"messages apply {time.perf_counter() - begun:.1f} s, longest pause {pauses.worst * 1000:.0f} ms")
    notes.append(f"memory {redis.info('memory')['used_memory_human']}")

    left = len(before) - WAKES - HISTORY
    gone = [(central, "o", OLD), (member, "w", AWAY)]
    gone_keys = {
        store.key(kind, f"{tag}{n:010d}")
        for store, tag, size in gone
        for n in range(size)
        for kind in ("item", "history", "entry")
    }
    left -= len(gone_keys & before.keys())
    with Pauses() as pauses:
        begun = time.perf_counter()
        while redis.dbsize() > left + 2 and time.perf_counter() - begun < 150:
            time.sleep(0.2)
    notes.append(f"ends seen after {time.perf_counter() - begun:.0f} s, longest pause {pauses.worst * 1000:.0f} ms")
    time.sleep(closed_life.SWEEP_AFTER_MS / 1000 + 1)

    passes: list[float] = []

    def sweep(store: InboxStore) -> None:
        while redis.zcount(store.key(ENDING), "-inf", now_ms()):
            one = time.perf_counter()
            store.redeliver(now_ms(), 300_000)
            passes.append(time.perf_counter() - one)

    for store in (central, member):
        redis.delete(store.key(ENDING, "after"))
    begun = time.perf_counter()
    with Pauses() as pauses:
        threads = [
            threading.Thread(target=sweep, args=(InboxStore(redis, world=world),)) for world in ("", "", "", "", "m1")
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(120)
    notes.append(
        f"five sweepers at once: {len(passes)} passes, {time.perf_counter() - begun:.1f} s, slowest pass"
        f" {max(passes) * 1000:.0f} ms, longest pause {pauses.worst * 1000:.0f} ms"
    )

    after = _digests(redis)
    indexes = (":inbox:address:", ":inbox:open-size:", ":inbox:ending", ":inbox:delivered:built", ":inbox:pool")
    touched = {key for key in before.keys() | after.keys() if before.get(key) != after.get(key)}
    lost = {key for key in touched if key not in after and not any(part in key for part in indexes)}
    marked = {key for key in before if key.startswith((wakes, history))} | (gone_keys & before.keys())
    assert not [*(lost ^ marked)][:5]
    assert not [key for key in touched - lost if not any(part in key for part in indexes)][:5]
    ids = {
        member_id
        for key in redis.scan_iter(match=f"{ROOT}*:inbox:address:*", count=2000)
        for member_id in redis.zrange(key, 0, -1)
    }
    expected = {f"{tag}{n:010d}" for tag, size in (("n", RENEWED), ("r", RECENT), ("p", OPEN)) for n in range(size)}
    assert not [*(ids ^ expected)][:5]
    assert {item.id for item in central.open_items("master@big")} == {f"p{n:010d}" for n in range(OPEN)}
    assert len(central.inbox("master@big")) == RENEWED + RECENT + OPEN
    assert redis.zcount(central.key(ENDING), "-inf", now_ms() + 86_400_000) == 0
    notes.append(f"{len(after)} keys left, {redis.info('memory')['used_memory_human']}")

    assert closed_life.run(redis, True, now_ms(), sooner=given)[closed_life.SOONER] == 0
    closed_life.run(redis, True, now_ms(), undo=True)
    assert not raw.exists(*list(gone_keys)[:5000])
    with pytest.raises(Gone):
        central.get(f"o{7:010d}")
    warnings.warn("PROOF " + " | ".join(notes), stacklevel=1)
