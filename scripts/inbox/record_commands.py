"""The Redis commands the inbox sends, answered over records: each key is one record holding its type, value and end.

A command reads and writes through a View, so every command of one transaction sees the ones before it. Answers are
those of redis-py with decode_responses on.
"""

import json
import math
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol

from redis.exceptions import DataError, ResponseError

STRING, HASH, LIST, SET, ZSET = "string", "hash", "list", "set", "zset"
WRONG_TYPE = "WRONGTYPE Operation against a key holding the wrong kind of value"


class Source(Protocol):
    def get(self, key: str) -> bytes | None: ...

    def put(self, key: str, value: bytes, life_s: int = 0) -> None: ...

    def drop(self, key: str) -> None: ...


@dataclass(frozen=True)
class Kept:
    kind: str
    value: Any
    ends: int = 0


def now_ms() -> int:
    return time.time_ns() // 1_000_000


def encode(kept: Kept) -> bytes:
    return json.dumps({"t": kept.kind, "v": kept.value, "x": kept.ends}, ensure_ascii=False).encode()


def decode(raw: bytes | None, now: int) -> Kept | None:
    """What a record holds, None when it holds nothing or its end passed."""
    if raw is None:
        return None
    found = json.loads(raw)
    if found["x"] and found["x"] <= now:
        return None
    return Kept(found["t"], found["v"], found["x"])


@dataclass
class View:
    source: Source
    address: Callable[[str], str]
    now: int
    published: list[tuple[str, str]] = field(default_factory=list[tuple[str, str]])

    def held(self, key: str) -> Kept | None:
        return decode(self.source.get(self.address(key)), self.now)

    def value(self, key: str, kind: str, empty: Any) -> Any:
        """The value under key, empty when there is none; a key of another type is refused."""
        kept = self.held(key)
        if kept is None:
            return empty
        if kept.kind != kind:
            raise ResponseError(WRONG_TYPE)
        return kept.value

    def keep(self, key: str, kind: str, value: Any, ends: int | None = None) -> None:
        """Write value under key with the end it has, or ends; an empty container is no key at all."""
        if kind != STRING and not value:
            return self.drop(key)
        if ends is None:
            kept = self.held(key)
            ends = kept.ends if kept else 0
        life_s = math.ceil(max(ends - self.now, 1) / 1000) + 1 if ends else 0
        self.source.put(self.address(key), encode(Kept(kind, value, ends)), life_s)

    def drop(self, key: str) -> None:
        self.source.drop(self.address(key))


def _text(value: Any) -> str:
    if value is None or isinstance(value, bool):
        raise DataError(f"Invalid input of type: {type(value).__name__!r}")
    return value.decode() if isinstance(value, bytes) else str(value)


def _slice(values: list[Any], start: int, end: int) -> list[Any]:
    size = len(values)
    first = max(start + size if start < 0 else start, 0)
    last = end + size if end < 0 else end
    return values[first : last + 1] if last >= first else []


def ping(view: View) -> bool:
    return True


def publish(view: View, channel: str, message: Any) -> int:
    view.published.append((channel, _text(message)))
    return 0


def exists(view: View, *keys: str) -> int:
    return sum(view.held(key) is not None for key in keys)


def delete(view: View, *keys: str) -> int:
    gone = 0
    for key in keys:
        gone += view.held(key) is not None
        view.drop(key)
    return gone


def kind_of(view: View, key: str) -> str:
    kept = view.held(key)
    return kept.kind if kept else "none"


def pexpire(
    view: View, key: str, life_ms: int, nx: bool = False, xx: bool = False, gt: bool = False, lt: bool = False
) -> bool:
    kept = view.held(key)
    if kept is None:
        return False
    ends = view.now + int(life_ms)
    later = kept.ends != 0 and ends > kept.ends
    earlier = kept.ends == 0 or ends < kept.ends
    if (nx and kept.ends) or (xx and not kept.ends) or (gt and not later) or (lt and not earlier):
        return False
    if ends <= view.now:
        view.drop(key)
    else:
        view.keep(key, kept.kind, kept.value, ends)
    return True


def expire(view: View, key: str, life_s: int, **when: bool) -> bool:
    return pexpire(view, key, int(life_s) * 1000, **when)


def pttl(view: View, key: str) -> int:
    kept = view.held(key)
    if kept is None:
        return -2
    return kept.ends - view.now if kept.ends else -1


def ttl(view: View, key: str) -> int:
    left = pttl(view, key)
    return left if left < 0 else (left + 500) // 1000


def get(view: View, key: str) -> str | None:
    return view.value(key, STRING, None)


def mget(view: View, keys: Any, *args: str) -> list[str | None]:
    found = [view.held(key) for key in ([keys] if isinstance(keys, str) else [*keys]) + [*args]]
    return [kept.value if kept and kept.kind == STRING else None for kept in found]


def put(
    view: View,
    key: str,
    value: Any,
    ex: int | None = None,
    px: int | None = None,
    nx: bool = False,
    xx: bool = False,
) -> bool | None:
    held = view.held(key) is not None
    if (nx and held) or (xx and not held):
        return None
    life = int(ex) * 1000 if ex is not None else int(px or 0)
    view.keep(key, STRING, _text(value), view.now + life if life else 0)
    return True


def incrby(view: View, key: str, amount: int = 1) -> int:
    total = int(view.value(key, STRING, "0")) + int(amount)
    view.keep(key, STRING, str(total))
    return total


def decrby(view: View, key: str, amount: int = 1) -> int:
    return incrby(view, key, -int(amount))


def _hash(view: View, key: str) -> dict[str, str]:
    return dict(view.value(key, HASH, {}))


def hset(view: View, name: str, key: Any = None, value: Any = None, mapping: Mapping[Any, Any] | None = None) -> int:
    pairs = {_text(k): _text(v) for k, v in {**({key: value} if key is not None else {}), **(mapping or {})}.items()}
    if not pairs:
        raise DataError("'hset' with no key value pairs")
    held = _hash(view, name)
    view.keep(name, HASH, {**held, **pairs})
    return len(pairs.keys() - held.keys())


def hsetnx(view: View, name: str, key: str, value: Any) -> int:
    return 0 if hexists(view, name, key) else hset(view, name, key, value)


def hincrby(view: View, name: str, key: str, amount: int = 1) -> int:
    total = int(_hash(view, name).get(key, "0")) + int(amount)
    hset(view, name, key, total)
    return total


def hget(view: View, name: str, key: str) -> str | None:
    return _hash(view, name).get(key)


def hgetall(view: View, name: str) -> dict[str, str]:
    return _hash(view, name)


def hmget(view: View, name: str, keys: Any, *args: str) -> list[str | None]:
    held = _hash(view, name)
    return [held.get(key) for key in ([keys] if isinstance(keys, str) else [*keys]) + [*args]]


def hexists(view: View, name: str, key: str) -> bool:
    return key in _hash(view, name)


def hdel(view: View, name: str, *keys: str) -> int:
    held = _hash(view, name)
    gone = held.keys() & {_text(key) for key in keys}
    if gone:
        view.keep(name, HASH, {key: value for key, value in held.items() if key not in gone})
    return len(gone)


def _list(view: View, key: str) -> list[str]:
    return list(view.value(key, LIST, []))


def rpush(view: View, name: str, *values: Any) -> int:
    held = [*_list(view, name), *(_text(value) for value in values)]
    view.keep(name, LIST, held)
    return len(held)


def lpush(view: View, name: str, *values: Any) -> int:
    held = [*(_text(value) for value in reversed(values)), *_list(view, name)]
    view.keep(name, LIST, held)
    return len(held)


def lrange(view: View, name: str, start: int, end: int) -> list[str]:
    return _slice(_list(view, name), start, end)


def lset(view: View, name: str, index: int, value: Any) -> bool:
    held = _list(view, name)
    if not held:
        raise ResponseError("no such key")
    if not -len(held) <= index < len(held):
        raise ResponseError("index out of range")
    held[index] = _text(value)
    view.keep(name, LIST, held)
    return True


def ltrim(view: View, name: str, start: int, end: int) -> bool:
    held = _list(view, name)
    if held:
        view.keep(name, LIST, _slice(held, start, end))
    return True


def _set(view: View, key: str) -> set[str]:
    return set(view.value(key, SET, []))


def sadd(view: View, name: str, *values: Any) -> int:
    held = _set(view, name)
    added = {_text(value) for value in values} - held
    if added:
        view.keep(name, SET, sorted(held | added))
    return len(added)


def srem(view: View, name: str, *values: Any) -> int:
    held = _set(view, name)
    gone = held & {_text(value) for value in values}
    if gone:
        view.keep(name, SET, sorted(held - gone))
    return len(gone)


def smembers(view: View, name: str) -> set[str]:
    return _set(view, name)


def scard(view: View, name: str) -> int:
    return len(_set(view, name))


def sismember(view: View, name: str, value: Any) -> int:
    return int(_text(value) in _set(view, name))


def smismember(view: View, name: str, values: Any, *args: Any) -> list[int]:
    held = _set(view, name)
    return [int(_text(value) in held) for value in ([values] if isinstance(values, str) else [*values]) + [*args]]


def _zset(view: View, key: str) -> dict[str, float]:
    return dict(view.value(key, ZSET, {}))


def _ordered(held: dict[str, float]) -> list[tuple[str, float]]:
    return sorted(((member, float(score)) for member, score in held.items()), key=lambda row: (row[1], row[0]))


def _rows(rows: list[tuple[str, float]], withscores: bool) -> list[Any]:
    return rows if withscores else [member for member, _ in rows]


def zadd(view: View, name: str, mapping: Mapping[Any, Any], nx: bool = False, xx: bool = False) -> int:
    if not mapping:
        raise DataError("ZADD requires at least one element/score pair")
    held = _zset(view, name)
    given = {_text(member): float(score) for member, score in mapping.items()}
    written = {
        member: score for member, score in given.items() if not (nx and member in held or xx and member not in held)
    }
    added = len(written.keys() - held.keys())
    if written:
        view.keep(name, ZSET, {**held, **written})
    return added


def zrem(view: View, name: str, *values: Any) -> int:
    held = _zset(view, name)
    gone = held.keys() & {_text(value) for value in values}
    if gone:
        view.keep(name, ZSET, {member: score for member, score in held.items() if member not in gone})
    return len(gone)


def zcard(view: View, name: str) -> int:
    return len(_zset(view, name))


def zscore(view: View, name: str, value: Any) -> float | None:
    score = _zset(view, name).get(_text(value))
    return None if score is None else float(score)


def zrange(view: View, name: str, start: int, end: int, desc: bool = False, withscores: bool = False) -> list[Any]:
    rows = _ordered(_zset(view, name))
    return _rows(_slice(rows[::-1] if desc else rows, start, end), withscores)


def _bound(text: Any, low: bool) -> Callable[[float], bool]:
    raw = str(text)
    edge = float(raw.removeprefix("("))
    if raw.startswith("("):
        return (lambda score: score > edge) if low else (lambda score: score < edge)
    return (lambda score: score >= edge) if low else (lambda score: score <= edge)


def zrangebyscore(
    view: View,
    name: str,
    min: Any,
    max: Any,
    start: int | None = None,
    num: int | None = None,
    withscores: bool = False,
) -> list[Any]:
    above, below = _bound(min, True), _bound(max, False)
    rows = [row for row in _ordered(_zset(view, name)) if above(row[1]) and below(row[1])]
    if start is not None and num is not None:
        rows = rows[start : start + num] if num >= 0 else rows[start:]
    return _rows(rows, withscores)


COMMANDS: dict[str, Callable[..., Any]] = {
    command.__name__: command
    for command in (
        ping, publish, exists, delete, pexpire, expire, pttl, ttl, get, mget, incrby, decrby, hset, hsetnx, hincrby,
        hget, hgetall, hmget, hexists, hdel, rpush, lpush, lrange, lset, ltrim, sadd, srem, smembers, scard, sismember,
        smismember, zadd, zrem, zcard, zscore, zrange, zrangebyscore,
    )
} | {"set": put, "type": kind_of, "incr": incrby, "decr": decrby}  # fmt: skip
READS = frozenset(
    "ping exists pttl ttl get mget type hget hgetall hmget hexists lrange smembers scard sismember smismember zcard "
    "zscore zrange zrangebyscore".split()
)
EVERY_ARGUMENT = frozenset({"exists", "delete", "mget"})
NO_KEY = frozenset({"ping", "publish"})


def keys_in(name: str, args: tuple[Any, ...], kwargs: Mapping[str, Any]) -> list[str]:
    """The keys one call names."""
    if name in NO_KEY:
        return []
    if name not in EVERY_ARGUMENT:
        return [str(args[0] if args else kwargs.get("name", kwargs.get("key")))]
    return [str(key) for part in args for key in ([part] if isinstance(part, str) else part)]
