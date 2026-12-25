"""Moves every key the swarm's client serves between Redis and NATS records.

A move copies while the swarm works and reads each key back, then holds the gate, waits until every process has seen
that, copies what changed since the same way and only then opens the gate on the new side. A move that fails before that
opens the gate where the keys were; one that is killed or loses NATS leaves it held under its own name, and release
opens it. A key that changes on the side being left while the gate is held stops the move: some process does not follow
the gate. While the keys are in NATS no user of the swarm may write them on Redis, so a process of an older release
fails instead; a Redis that starts again forgets that, count says so and stop-writes puts it back. Prints counts and
names only, and writes nothing without --apply.
"""

import argparse
import hashlib
import itertools
import json
import os
import secrets
import signal
import socket
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from importlib import import_module
from typing import Any

from scripts.inbox import redis_acl, write_stop
from scripts.inbox.record_client import (
    GATE,
    HELD,
    ON_RECORDS,
    ON_REDIS,
    TRUSTED_S,
    StoreClient,
    open_records,
    side_of,
)
from scripts.inbox.record_layout import HASH, LIST, NONE, SET, STREAM, STRING, ZSET, View, head_of
from scripts.inbox.record_store import Answering
from scripts.inbox.records import DROPPED_LIFE_S, Records, Step, Write

RIGHTS = "_rights"
NOT_OURS = "the gate is no longer this move's: another move or a release wrote it"
ROOTS = tuple(f"{root}:*" for root in write_stop.SWARM)
PAGE = 500
SETTLE_S = TRUSTED_S + 15.0
ROUNDED_MS = 1
GONE = -2
READ: dict[str, Callable[[Any, str], Any]] = {
    STRING: lambda redis, key: redis.get(key),
    HASH: lambda redis, key: redis.hgetall(key),
    LIST: lambda redis, key: redis.lrange(key, 0, -1),
    SET: lambda redis, key: redis.smembers(key),
    ZSET: lambda redis, key: redis.zrange(key, 0, -1, withscores=True),
    STREAM: lambda redis, key: redis.xrange(key),
}
WRITE: dict[str, Callable[[Any, str, Any], Any]] = {
    STRING: lambda redis, key, value: redis.set(key, value),
    HASH: lambda redis, key, value: redis.hset(key, mapping=value),
    LIST: lambda redis, key, value: redis.rpush(key, *value),
    SET: lambda redis, key, value: redis.sadd(key, *value),
    ZSET: lambda redis, key, value: redis.zadd(key, value),
    STREAM: lambda redis, key, value: [redis.xadd(key, fields, id=entry) for entry, fields in value],
}


class MoveError(RuntimeError):
    pass


@dataclass(frozen=True)
class Kept:
    kind: str
    value: Any
    ends: int = 0

    def mark(self) -> tuple[str, int]:
        """What tells this value from another one, and when it ends."""
        plain = json.dumps([self.kind, self.value], sort_keys=True, ensure_ascii=False)
        return hashlib.sha256(plain.encode()).hexdigest(), self.ends


Marks = dict[str, tuple[str, int]]


def _same(one: tuple[str, int] | None, other: tuple[str, int] | None) -> bool:
    if one is None or other is None:
        return one is other
    return one[0] == other[0] and bool(one[1]) == bool(other[1]) and abs(one[1] - other[1]) <= ROUNDED_MS


def _plain(kind: str, value: Any) -> Any:
    if kind == SET:
        return sorted(value)
    if kind == ZSET:
        return {member: float(score) for member, score in value}
    return [[entry, fields] for entry, fields in value] if kind == STREAM else value


def read_page(redis: Any, keys: Iterable[str]) -> dict[str, Kept]:
    """What redis, on either side, holds under keys; a key that ended meanwhile is left out."""
    wanted = [*keys]
    with redis.pipeline(transaction=False) as pipe:
        for key in wanted:
            pipe.type(key)
            pipe.pexpiretime(key)
        rows: list[Any] = pipe.execute()
    kinds = {
        key: (kind, max(ends, 0))
        for key, kind, ends in zip(wanted, rows[::2], rows[1::2])
        if kind != NONE and ends != GONE
    }
    with redis.pipeline(transaction=False) as pipe:
        for key, (kind, _) in kinds.items():
            READ[kind](pipe, key)
        values: list[Any] = pipe.execute()
    return {
        key: Kept(kind, _plain(kind, value), ends)
        for (key, (kind, ends)), value in zip(kinds.items(), values)
        if value or (kind == STRING and value is not None)
    }


@dataclass
class Fresh:
    """The records of keys written over nothing."""

    writes: dict[str, Write] = field(default_factory=dict[str, Write])

    def get(self, key: str) -> bytes | None:
        return None

    def put(self, key: str, value: bytes, life_s: int = 0, notes: Mapping[str, str] | None = None) -> None:
        self.writes[key] = Write(value, life_s, notes or {})

    def drop(self, key: str) -> None:
        self.writes[key] = Write(None, DROPPED_LIFE_S)

    def parts(self, names: list[str]) -> dict[str, bytes]:
        return {}

    def parts_under(self, root: str, beside: str) -> dict[str, bytes]:
        return {}

    def put_part(self, name: str, value: bytes | None, fresh: bool) -> None:
        self.writes[name] = Write(value)


def _to_records(records: Records, page: Mapping[str, Kept | None]) -> None:
    now = records.now_ms()
    source = Fresh()
    view = View(source, now)
    for key, kept in page.items():
        if kept is None:
            source.drop(head_of(key))
            continue
        body = view.opened(key, kept.kind)
        if kept.kind == STRING:
            body.write(kept.value)
        elif kept.kind in (LIST, STREAM):
            body.append(kept.value)
        else:
            body.update(dict.fromkeys(kept.value, 1) if kept.kind == SET else kept.value)
        entry = view.entry(key)
        entry.ends = kept.ends
        if kept.kind == STREAM:
            entry.marks["last"] = kept.value[-1][0]
    view.flush()
    records.load(source.writes)


def _to_redis(redis: Any, page: Mapping[str, Kept | None]) -> None:
    with redis.pipeline(transaction=False) as pipe:
        pipe.delete(*page)
        for key, kept in page.items():
            if kept is None:
                continue
            WRITE[kept.kind](pipe, key, kept.value)
            if kept.ends:
                pipe.pexpireat(key, kept.ends)
        pipe.execute()


class Side:
    """One of the two stores, read and written the same way."""

    def __init__(self, base: Any, records: Answering, name: str) -> None:
        self.base, self.records, self.name = base, records, name
        self.redis: Any = base if name == ON_REDIS else _always_records(base, records)

    def keys(self) -> set[str]:
        return {str(key) for root in ROOTS for key in self.redis.scan_iter(match=root, count=1000)}

    def now_ms(self) -> int:
        seconds, micros = self.redis.time()
        return seconds * 1000 + micros // 1000

    def marks(self) -> Marks:
        pages = itertools.batched(sorted(self.keys()), PAGE)
        return {key: kept.mark() for page in pages for key, kept in read_page(self.redis, page).items()}

    def write(self, page: Mapping[str, Kept | None]) -> None:
        if self.name == ON_REDIS:
            _to_redis(self.base, page)
        else:
            for records in dict.fromkeys((self.records, self.records.logins)):
                held = {key: kept for key, kept in page.items() if self.records.of(key) is records}
                _to_records(records, held)


def _always_records(redis: Any, records: Answering) -> StoreClient:
    class Here(StoreClient):
        needs_redis = True

        def on_records(self) -> bool:
            return True

    return Here(redis, lambda: records)


def copy(source: Side, target: Side, known: Marks) -> Marks:
    """Write to target every key of source that known does not hold as it is, read each one back, and drop the ones
    source lost."""
    found: Marks = {}
    for page in itertools.batched(sorted(source.keys()), PAGE):
        held = read_page(source.redis, page)
        marks = {key: kept.mark() for key, kept in held.items()}
        if changed := {key: held[key] for key, mark in marks.items() if not _same(known.get(key), mark)}:
            target.write(changed)
            stored = {key: kept.mark() for key, kept in read_page(target.redis, changed).items()}
            if wrong := _differ({key: marks[key] for key in changed}, stored, target.now_ms()):
                raise MoveError(f"{len(wrong)} keys of the copy differ")
        found |= marks
    for page in itertools.batched(sorted(known.keys() - found.keys()), PAGE):
        target.write(dict.fromkeys(page))
    return found


def _differ(one: Marks, later: Marks, now: int) -> list[str]:
    """The keys that are not the same on both, leaving out those that later lost because their end came before now."""
    wrong = [key for key in one.keys() | later.keys() if not _same(one.get(key), later.get(key))]
    return [key for key in wrong if key in later or not 0 < one[key][1] <= now]


def _turn(records: Records, was: bytes | None, to: bytes) -> None:
    """Write the gate if it still says was; another move or a release wrote it otherwise."""

    def body(step: Step) -> None:
        if step.get(GATE) != was:
            raise MoveError(NOT_OURS)
        step.put(GATE, to)

    records.run(body)


def _holder(gate: bytes | None) -> tuple[str, str]:
    """The side the keys of a held gate were on, and who holds it."""
    if side_of(gate) != HELD or gate is None:
        raise MoveError("the gate is not held")
    _, source, owner = gate.decode().split()
    return source, owner


def _saved(records: Records) -> dict[str, write_stop.Rights]:
    raw = records.get(RIGHTS).value
    return json.loads(raw) if raw else {}


def _stop_writes(redis: Any, records: Records, gate: bytes) -> None:
    """Take the right to write the swarm's keys on Redis from its users, once what they had is kept in NATS."""
    saved = _saved(records) | write_stop.writers(redis)

    def body(step: Step) -> None:
        if step.get(GATE) != gate:
            raise MoveError(NOT_OURS)
        step.put(RIGHTS, json.dumps(saved).encode())

    records.run(body)
    write_stop.stop(redis)


def _give_back(redis: Any, records: Records, source: Any) -> None:
    """Give the users their rights back, a hive's as its records on source name them now. A hive user whose hive is not
    in the index there was revoked while Redis could not drop it, so it gets nothing back and is dropped."""
    if not (saved := _saved(records)):
        return
    strays = write_stop.strays(redis, source)
    write_stop.give(redis, {user: held for user, held in saved.items() if user not in strays})
    redis_acl.end(source, *strays)
    write_stop.regrant(source)
    records.run(lambda step: step.drop(RIGHTS))


def _follow(redis: Any, records: Records, side: str, gate: bytes) -> None:
    """Let the swarm's users write on Redis while the keys are there and not while they are in NATS."""
    if side == ON_RECORDS:
        _stop_writes(redis, records, gate)
    else:
        _give_back(redis, records, redis)


def stop_again(redis: Any, records: Records) -> None:
    """Put the write stop back after a Redis that started again rebuilt its users."""
    gate = records.get(GATE).value
    if gate is None or side_of(gate) != ON_RECORDS:
        raise MoveError("the keys are not in NATS, so Redis has to take writes")
    _stop_writes(redis, records, gate)


def release(redis: Any, records: Records, owner: str) -> None:
    """Open the gate where the keys were, for a move that ended without it. A move that still runs then fails."""
    gate = records.get(GATE).value
    source, holder = _holder(gate)
    if owner != holder or gate is None:
        raise MoveError(f"the gate is held by {holder}, not by {owner}")
    _follow(redis, records, source, gate)
    _turn(records, gate, source.encode())


def move(redis: Any, records: Answering, to: str, settle_s: float = SETTLE_S) -> dict[str, float]:
    """Move every key to one side; how many there are and how long the swarm was held."""
    source = Side(redis, records, ON_REDIS if to == ON_RECORDS else ON_RECORDS)
    target = Side(redis, records, to)
    gate = records.get(GATE).value
    if side_of(gate) == HELD:
        holder = _holder(gate)[1]
        raise MoveError(
            f"the gate is held by {holder}; once that process is gone, run release --owner {holder} --apply"
        )
    if side_of(gate) != source.name:
        raise MoveError(f"the keys are not on {source.name}, where a move to {to} starts")
    if strangers := write_stop.unknown(redis):
        raise MoveError(f"the write stop does not know {', '.join(strangers)}")
    held = f"{HELD} {source.name} {socket.gethostname()}:{os.getpid()}:{secrets.token_hex(4)}".encode()
    now, begun = gate, time.monotonic()
    try:
        if to == ON_REDIS:
            _give_back(redis, records, source.redis)
        ahead = copy(source, target, dict.fromkeys(target.keys(), ("", 0)))
        begun = time.monotonic()
        _turn(records, gate, held)
        now = held
        time.sleep(settle_s)
        if to == ON_RECORDS:
            _stop_writes(redis, records, held)
        moved = copy(source, target, ahead)
        there = target.marks() if to == ON_REDIS else {key: moved.get(key, ("", 0)) for key in target.keys()}
        if wrong := _differ(moved, there, target.now_ms()):
            raise MoveError(f"{len(wrong)} keys are on one side only or not the same")
        if wrong := _differ(moved, source.marks(), source.now_ms()):
            raise MoveError(f"{len(wrong)} keys changed while the gate was held: a process does not follow it")
    except BaseException:
        _follow(redis, records, source.name, now or b"")
        if now == held:
            _turn(records, held, source.name.encode())
        raise
    try:
        _turn(records, held, to.encode())
    except MoveError:
        gate = records.get(GATE).value
        if side_of(gate) == source.name:
            _follow(redis, records, source.name, gate or b"")
        raise
    return {"keys moved": len(moved), "held seconds": round(time.monotonic() - begun, 1)}


def counts(redis: Any, records: Answering) -> dict[str, Any]:
    raw = records.get(GATE).value
    side = _holder(raw)[0] if side_of(raw) == HELD else side_of(raw)
    return {
        "the keys are in": raw.decode() if raw else ON_REDIS,
        "keys on Redis": len(Side(redis, records, ON_REDIS).keys()),
        "keys in NATS": len(Side(redis, records, ON_RECORDS).keys()),
        "may write the swarm's keys on Redis": sorted(write_stop.writers(redis)),
        "hive users on Redis whose hive is not in the index": write_stop.strays(
            redis, Side(redis, records, side).redis
        ),
        "unknown to the write stop": write_stop.unknown(redis),
    }


def _stop(*_: object) -> None:
    raise SystemExit(128 + signal.SIGTERM)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m scripts.inbox.records_move", description=__doc__)
    parser.add_argument("step", choices=["provision", "count", "to-nats", "to-redis", "release", "stop-writes"])
    parser.add_argument("--apply", action="store_true", help="do the step; without it only count")
    parser.add_argument("--replicas", type=int, default=3)
    parser.add_argument("--owner", default="", help="who holds the gate to release, as count prints it")
    args = parser.parse_args(argv)
    signal.signal(signal.SIGTERM, _stop)
    swarm_store: Any = import_module("scripts.swarm.store")
    client: Any = swarm_store.redis_client()
    redis, records = client.base if isinstance(client, StoreClient) else client, open_records()
    if args.step == "provision":
        records.provision(args.replicas)
    elif args.step == "release" and args.apply:
        release(redis, records, args.owner)
    elif args.step == "stop-writes" and args.apply:
        stop_again(redis, records)
    elif args.step != "count" and args.apply:
        print(json.dumps(move(redis, records, ON_RECORDS if args.step == "to-nats" else ON_REDIS)))
    print(json.dumps(counts(redis, records)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
