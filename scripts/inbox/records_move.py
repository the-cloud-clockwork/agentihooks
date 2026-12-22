"""Moves the inbox and seat keys between Redis and NATS records while every inbox write waits.

count reads and prints how many keys each store holds. to-nats and to-redis print the same without --apply; with it they
hold the switch, make the other store an exact copy, compare the two and only then point the switch at it. A move that
fails before that leaves the inbox where it was. Prints counts only.
"""

import argparse
import hashlib
import itertools
import json
from collections.abc import Callable, Iterator
from importlib import import_module
from typing import Any

from scripts.inbox import record_client, record_commands
from scripts.inbox.record_client import GATE, HELD, ON_RECORDS, ON_REDIS, SWITCH, address, owned
from scripts.inbox.record_commands import HASH, LIST, SET, STRING, ZSET, Kept, decode
from scripts.inbox.records import Records, Step, parts_of
from scripts.swarm.keyspace import ROOT

PAGE = 200
READ: dict[str, Callable[[Any, str], Any]] = {
    STRING: lambda pipe, key: pipe.get(key),
    HASH: lambda pipe, key: pipe.hgetall(key),
    LIST: lambda pipe, key: pipe.lrange(key, 0, -1),
    SET: lambda pipe, key: pipe.smembers(key),
    ZSET: lambda pipe, key: pipe.zrange(key, 0, -1, withscores=True),
}
WRITE: dict[str, Callable[[Any, str, Any], Any]] = {
    STRING: lambda pipe, key, value: pipe.set(key, value),
    HASH: lambda pipe, key, value: pipe.hset(key, mapping=value),
    LIST: lambda pipe, key, value: pipe.rpush(key, *value),
    SET: lambda pipe, key, value: pipe.sadd(key, *value),
    ZSET: lambda pipe, key, value: pipe.zadd(key, value),
}


class MoveError(RuntimeError):
    pass


def _plain(kind: str, value: Any) -> Any:
    if kind == SET:
        return sorted(value)
    return {member: float(score) for member, score in value} if kind == ZSET else value


def redis_names(redis: Any) -> list[str]:
    return sorted({str(key) for key in redis.scan_iter(match=f"{ROOT}:*", count=1000) if owned(str(key))})


def from_redis(redis: Any, names: list[str]) -> dict[str, Kept]:
    """What Redis holds under names; a key that ended meanwhile is left out."""
    with redis.pipeline(transaction=False) as pipe:
        for name in names:
            pipe.type(name)
            pipe.pttl(name)
        rows: list[Any] = pipe.execute()
    kinds = {name: (kind, life) for name, kind, life in zip(names, rows[::2], rows[1::2]) if kind != "none"}
    now = record_commands.now_ms()
    with redis.pipeline(transaction=False) as pipe:
        for name, (kind, _) in kinds.items():
            READ[kind](pipe, name)
        values: list[Any] = pipe.execute()
    return {
        name: Kept(kind, _plain(kind, value), now + life if life > 0 else 0)
        for (name, (kind, life)), value in zip(kinds.items(), values)
        if value or kind == STRING and value is not None
    }


def from_records(records: Records, names: list[str]) -> dict[str, Kept]:
    now = record_commands.now_ms()
    found = records.many([address(name) for name in names])
    kept = {name: decode(found[address(name)].value, now) for name in names}
    return {name: entry for name, entry in kept.items() if entry is not None}


def record_names(records: Records) -> list[str]:
    return sorted(key for key in (":".join(parts_of(name)) for name in records.names()) if owned(key))


def pages(names: list[str]) -> Iterator[list[str]]:
    for page in itertools.batched(names, PAGE):
        yield [*page]


def digest(entries: dict[str, Kept]) -> str:
    """The same for the same keys and values on either store; an end is compared as set or not."""
    held = [[name, entries[name].kind, entries[name].value, entries[name].ends > 0] for name in sorted(entries)]
    return hashlib.sha256(json.dumps(held, sort_keys=True).encode()).hexdigest()


def _store_page(records: Records, page: dict[str, Kept], gone: list[str]) -> None:
    def body(step: Step) -> None:
        step.read.update(records.many([address(name) for name in (*page, *gone)]))
        view = record_commands.View(step, address, record_commands.now_ms())
        for name, kept in page.items():
            view.keep(name, kept.kind, kept.value, kept.ends)
        for name in gone:
            view.drop(name)

    records.run(body)


def copy_to_records(redis: Any, records: Records) -> int:
    """Make the records an exact copy of the inbox keys on Redis; how many keys there are."""
    names = redis_names(redis)
    left = sorted(set(record_names(records)) - set(names))
    for page in pages(left):
        _store_page(records, {}, page)
    for page in pages(names):
        entries = from_redis(redis, page)
        _store_page(records, entries, [name for name in page if name not in entries])
        if digest(entries) != digest(from_records(records, [*entries])):
            raise MoveError("the copy in NATS differs from Redis")
    if set(redis_names(redis)) - set(names):
        raise MoveError(
            "an inbox key appeared on Redis while the inbox was held: a process still runs an older release"
        )
    return len(names)


def copy_to_redis(redis: Any, records: Records) -> int:
    """Make the inbox keys on Redis an exact copy of the records; how many keys there are."""
    names = record_names(records)
    for page in pages(sorted(set(redis_names(redis)) - set(names))):
        redis.delete(*page)
    for page in pages(names):
        entries = from_records(records, page)
        with redis.pipeline() as pipe:
            pipe.delete(*page)
            for name, kept in entries.items():
                WRITE[kept.kind](pipe, name, kept.value)
                if kept.ends:
                    pipe.pexpire(name, max(kept.ends - record_commands.now_ms(), 1))
            pipe.execute()
        if digest(entries) != digest(from_redis(redis, [*entries])):
            raise MoveError("the copy on Redis differs from NATS")
    return len(names)


def _gate(records: Records, where: str) -> None:
    records.run(lambda step: step.put(GATE, where.encode()))


def move(redis: Any, records: Records, target: str) -> int:
    """Hold every inbox write, copy to target, then point both the switch and the gate at it."""
    source = redis.get(SWITCH) or ON_REDIS
    if source != (ON_REDIS if target == ON_RECORDS else ON_RECORDS):
        raise MoveError(f"the inbox is {source}, not where a move to {target} starts")
    redis.set(SWITCH, HELD)
    try:
        _gate(records, HELD)
        moved = copy_to_records(redis, records) if target == ON_RECORDS else copy_to_redis(redis, records)
    except BaseException:
        redis.set(SWITCH, source)
        _gate(records, source)
        raise
    _gate(records, target)
    redis.set(SWITCH, target)
    return moved


def counts(redis: Any, records: Records) -> dict[str, Any]:
    return {
        "inbox is in": redis.get(SWITCH) or ON_REDIS,
        "keys on Redis": len(redis_names(redis)),
        "keys in NATS": len(record_names(records)),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m scripts.inbox.records_move", description=__doc__)
    parser.add_argument("step", choices=["provision", "count", "to-nats", "to-redis"])
    parser.add_argument("--apply", action="store_true", help="move; without it only count")
    parser.add_argument("--replicas", type=int, default=3)
    args = parser.parse_args(argv)
    swarm_store: Any = import_module("scripts.swarm.store")
    client: Any = swarm_store.redis_client()
    redis = client.base if isinstance(client, record_client.RoutedRedis) else client
    records = record_client.open_records()
    if args.step == "provision":
        records.provision(args.replicas)
    elif args.step != "count" and args.apply:
        target = ON_RECORDS if args.step == "to-nats" else ON_REDIS
        print(json.dumps({"moved": move(redis, records, target)}))
    print(json.dumps(counts(redis, records)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
