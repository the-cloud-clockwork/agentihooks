"""The Redis commands the swarm sends, answered over records. Answers are those of redis-py with decode_responses on.

A command reads and writes through a View, so every command of one step sees the ones before it.
"""

import bisect
import math
from collections.abc import Callable, Iterable, Mapping
from typing import Any

from scripts.inbox.record_layout import HASH, LIST, NONE, SET, STREAM, STRING, ZSET, Entry, Items, Table, Text, View
from scripts.storage.errors import BadValue, StoreRefused

NO_KEY = "no such key"


def _text(value: Any) -> str:
    if value is None or isinstance(value, bool):
        raise BadValue(f"Invalid input of type: {type(value).__name__!r}")
    return value.decode() if isinstance(value, bytes) else str(value)


def _listed(values: Any, more: Iterable[Any] = ()) -> list[Any]:
    several = isinstance(values, Iterable) and not isinstance(values, (str, bytes))
    return [*(values if several else [values]), *more]


def _span(size: int, start: int, end: int) -> tuple[int, int]:
    """The half open span a Redis range of start and end means in a list of size elements."""
    first = max(start + size if start < 0 else start, 0)
    last = end + size if end < 0 else end
    return first, max(min(last + 1, size), first)


def ping(view: View) -> bool:
    return True


def server_time(view: View) -> tuple[int, int]:
    return view.now // 1000, view.now % 1000 * 1000


def exists(view: View, *keys: str) -> int:
    return sum(view.entry(key).kind != NONE for key in keys)


def delete(view: View, *keys: str) -> int:
    gone = 0
    for key in keys:
        gone += view.entry(key).kind != NONE
        view.drop(key)
    return gone


def kind_of(view: View, key: str) -> str:
    return view.entry(key).kind


def _held(view: View, key: str) -> Entry:
    entry = view.entry(key)
    if entry.kind == NONE:
        raise StoreRefused(NO_KEY)
    return entry


def rename(view: View, src: str, dst: str) -> bool:
    entry = _held(view, src)
    if src == dst:
        return True
    ends, marks, found = entry.ends, dict(entry.marks), entry.body
    view.drop(dst)
    moved = view.opened(dst, entry.kind)
    if isinstance(found, Table):
        moved.update(found.all())
    elif isinstance(found, Items):
        moved.append(found.cut(0, len(found)))
    elif isinstance(found, Text):
        moved.write(found.read())
    target = view.entry(dst)
    target.ends, target.marks = ends, marks
    view.drop(src)
    return True


def renamenx(view: View, src: str, dst: str) -> bool:
    _held(view, src)
    return not exists(view, dst) and rename(view, src, dst)


def _end(view: View, key: str, ends: int) -> None:
    entry = view.entry(key)
    if ends and ends <= view.now:
        return view.drop(key)
    entry.ends, entry.changed = ends, True


def pexpireat(
    view: View, name: str, when: int, nx: bool = False, xx: bool = False, gt: bool = False, lt: bool = False
) -> bool:
    entry = view.entry(name)
    if entry.kind == NONE:
        return False
    ends = int(when)
    later = entry.ends != 0 and ends > entry.ends
    earlier = entry.ends == 0 or ends < entry.ends
    if (nx and entry.ends) or (xx and not entry.ends) or (gt and not later) or (lt and not earlier):
        return False
    _end(view, name, ends or 1)
    return True


def pexpire(view: View, name: str, time: int, **when: bool) -> bool:
    return pexpireat(view, name, view.now + int(time), **when)


def expire(view: View, name: str, time: int, **when: bool) -> bool:
    return pexpire(view, name, int(time) * 1000, **when)


def expireat(view: View, name: str, when: int, **only: bool) -> bool:
    return pexpireat(view, name, int(when) * 1000, **only)


def persist(view: View, name: str) -> bool:
    if not view.entry(name).ends:
        return False
    _end(view, name, 0)
    return True


def pttl(view: View, name: str) -> int:
    entry = view.entry(name)
    if entry.kind == NONE:
        return -2
    return entry.ends - view.now if entry.ends else -1


def pexpiretime(view: View, name: str) -> int:
    entry = view.entry(name)
    return -2 if entry.kind == NONE else entry.ends or -1


def ttl(view: View, name: str) -> int:
    left = pttl(view, name)
    return left if left < 0 else (left + 500) // 1000


def get(view: View, name: str) -> str | None:
    held: Text | None = view.held(name, STRING)
    return None if held is None else held.read()


def mget(view: View, keys: Any, *args: str) -> list[str | None]:
    names = _listed(keys, args)
    return [get(view, name) if view.entry(name).kind == STRING else None for name in names]


def strlen(view: View, name: str) -> int:
    return len((get(view, name) or "").encode())


def _life(view: View, ex: Any, px: Any, exat: Any, pxat: Any) -> int:
    """The moment one of the four ways to give an end names, 0 for none."""
    if ex is not None or px is not None:
        return view.now + (int(px) if ex is None else int(ex) * 1000)
    if exat is not None or pxat is not None:
        return int(pxat) if exat is None else int(exat) * 1000
    return 0


def put(view: View, name: str, value: Any, ex: Any = None, px: Any = None, **options: Any) -> Any:
    before = view.entry(name)
    held, ends = before.kind != NONE, before.ends
    answer = get(view, name) if options.get("get") else True
    if (options.get("nx") and held) or (options.get("xx") and not held):
        return answer if options.get("get") else None
    text = _text(value)
    if before.kind not in (NONE, STRING):
        view.drop(name)
    view.opened(name, STRING).write(text)
    _end(view, name, ends if options.get("keepttl") else _life(view, ex, px, options.get("exat"), options.get("pxat")))
    return answer


def setex(view: View, name: str, time: int, value: Any) -> bool:
    return put(view, name, value, ex=time)


def psetex(view: View, name: str, time_ms: int, value: Any) -> bool:
    return put(view, name, value, px=time_ms)


def setnx(view: View, name: str, value: Any) -> bool:
    return bool(put(view, name, value, nx=True))


def getdel(view: View, name: str) -> str | None:
    found = get(view, name)
    view.drop(name)
    return found


def _whole(text: str | None) -> int:
    try:
        return 0 if text is None else int(text)
    except ValueError:
        raise StoreRefused("value is not an integer or out of range") from None


def incrby(view: View, name: str, amount: int = 1) -> int:
    total = _whole(get(view, name)) + int(amount)
    view.opened(name, STRING).write(str(total))
    return total


def decrby(view: View, name: str, amount: int = 1) -> int:
    return incrby(view, name, -int(amount))


def _some(view: View, name: str, kind: str, members: Iterable[Any]) -> dict[str, Any]:
    held: Table | None = view.held(name, kind)
    return {} if held is None else held.some(_text(member) for member in members)


def _all(view: View, name: str, kind: str) -> dict[str, Any]:
    held: Table | None = view.held(name, kind)
    return {} if held is None else held.all()


def _size(view: View, name: str, kind: str) -> int:
    held = view.held(name, kind)
    return 0 if held is None else len(held)


def _remove(view: View, name: str, kind: str, members: Iterable[Any]) -> int:
    held: Table | None = view.held(name, kind)
    gone = 0 if held is None else held.remove([_text(member) for member in members])
    if gone:
        view.entry(name).changed = True
        view.settle(name)
    return gone


def hset(
    view: View,
    name: str,
    key: Any = None,
    value: Any = None,
    mapping: Mapping[Any, Any] | None = None,
    items: list[Any] | None = None,
) -> int:
    pairs = {_text(field): _text(text) for field, text in zip((items or [])[::2], (items or [])[1::2])}
    if key is not None:
        pairs[_text(key)] = _text(value)
    pairs |= {_text(field): _text(text) for field, text in (mapping or {}).items()}
    if not pairs:
        raise BadValue("'hset' with no key value pairs")
    return view.opened(name, HASH).update(pairs)


def hsetnx(view: View, name: str, key: str, value: Any) -> int:
    return 0 if hexists(view, name, key) else hset(view, name, key, value)


def hincrby(view: View, name: str, key: str, amount: int = 1) -> int:
    total = _whole(hget(view, name, key)) + int(amount)
    hset(view, name, key, total)
    return total


def hincrbyfloat(view: View, name: str, key: str, amount: float = 1.0) -> float:
    total = float(hget(view, name, key) or "0") + float(amount)
    hset(view, name, key, f"{total:.17g}")
    return total


def hget(view: View, name: str, key: Any) -> str | None:
    return _some(view, name, HASH, [key]).get(_text(key))


def hgetall(view: View, name: str) -> dict[str, str]:
    return _all(view, name, HASH)


def hkeys(view: View, name: str) -> list[str]:
    return [*_all(view, name, HASH)]


def hvals(view: View, name: str) -> list[str]:
    return [*_all(view, name, HASH).values()]


def hlen(view: View, name: str) -> int:
    return _size(view, name, HASH)


def hstrlen(view: View, name: str, key: str) -> int:
    return len((hget(view, name, key) or "").encode())


def hmget(view: View, name: str, keys: Any, *args: str) -> list[str | None]:
    wanted = _listed(keys, args)
    held = _some(view, name, HASH, wanted)
    return [held.get(_text(key)) for key in wanted]


def hexists(view: View, name: str, key: str) -> bool:
    return bool(_some(view, name, HASH, [key]))


def hdel(view: View, name: str, *keys: str) -> int:
    return _remove(view, name, HASH, keys)


def _elements(view: View, name: str, start: int, end: int) -> list[Any]:
    held: Items | None = view.held(name, LIST)
    return [] if held is None else held.cut(*_span(len(held), start, end))


def rpush(view: View, name: str, *values: Any) -> int:
    held: Items = view.opened(name, LIST)
    held.append([_text(value) for value in values])
    return len(held)


def lpush(view: View, name: str, *values: Any) -> int:
    held: Items = view.opened(name, LIST)
    held.prepend([_text(value) for value in reversed(values)])
    return len(held)


def lrange(view: View, name: str, start: int, end: int) -> list[str]:
    return _elements(view, name, int(start), int(end))


def lindex(view: View, name: str, index: int) -> str | None:
    size = llen(view, name)
    at = int(index) + size if int(index) < 0 else int(index)
    return _elements(view, name, at, at)[0] if 0 <= at < size else None


def llen(view: View, name: str) -> int:
    return _size(view, name, LIST)


def lset(view: View, name: str, index: int, value: Any) -> bool:
    size = llen(view, name)
    if not size:
        raise StoreRefused(NO_KEY)
    if not -size <= index < size:
        raise StoreRefused("index out of range")
    view.opened(name, LIST).change(index % size, _text(value))
    return True


def _keep(view: View, name: str, start: int, stop: int) -> None:
    view.opened(name, LIST).keep(start, stop)
    view.settle(name)


def ltrim(view: View, name: str, start: int, end: int) -> bool:
    if size := llen(view, name):
        _keep(view, name, *_span(size, int(start), int(end)))
    return True


def _popped(view: View, name: str, count: int | None, left: bool) -> Any:
    size = llen(view, name)
    if not size:
        return None
    taken = min(1 if count is None else count, size)
    values = _elements(view, name, 0, taken - 1) if left else _elements(view, name, size - taken, size - 1)[::-1]
    _keep(view, name, taken if left else 0, size if left else size - taken)
    return values[0] if count is None else values


def lpop(view: View, name: str, count: int | None = None) -> Any:
    return _popped(view, name, count, True)


def rpop(view: View, name: str, count: int | None = None) -> Any:
    return _popped(view, name, count, False)


def lrem(view: View, name: str, count: int, value: Any) -> int:
    held, wanted = lrange(view, name, 0, -1), _text(value)
    found = [index for index, element in enumerate(held) if element == wanted]
    gone = {*(found if not count else found[:count] if count > 0 else found[count:])}
    if gone:
        view.opened(name, LIST).replace([element for index, element in enumerate(held) if index not in gone])
        view.settle(name)
    return len(gone)


def sadd(view: View, name: str, *values: Any) -> int:
    given = dict.fromkeys((_text(value) for value in values), 1)
    if len(_some(view, name, SET, given)) == len(given):
        return 0
    return view.opened(name, SET).update(given)


def srem(view: View, name: str, *values: Any) -> int:
    return _remove(view, name, SET, values)


def smembers(view: View, name: str) -> set[str]:
    return {*_all(view, name, SET)}


def scard(view: View, name: str) -> int:
    return _size(view, name, SET)


def sismember(view: View, name: str, value: Any) -> int:
    return len(_some(view, name, SET, [value]))


def smismember(view: View, name: str, values: Any, *args: Any) -> list[int]:
    wanted = _listed(values, args)
    held = _some(view, name, SET, wanted)
    return [int(_text(value) in held) for value in wanted]


def zadd(
    view: View, name: str, mapping: Mapping[Any, Any], nx: bool = False, xx: bool = False, ch: bool = False
) -> int:
    if not mapping:
        raise BadValue("ZADD requires at least one element/score pair")
    given = {_text(member): float(score) for member, score in mapping.items()}
    held = _some(view, name, ZSET, given)
    written = {
        member: score
        for member, score in given.items()
        if not (nx and member in held or xx and member not in held) and held.get(member) != score
    }
    if not written:
        return 0
    added = view.opened(name, ZSET).update(written)
    return len(written) if ch else added


def zrem(view: View, name: str, *values: Any) -> int:
    return _remove(view, name, ZSET, values)


def zcard(view: View, name: str) -> int:
    return _size(view, name, ZSET)


def zscore(view: View, name: str, value: Any) -> float | None:
    score = _some(view, name, ZSET, [value]).get(_text(value))
    return None if score is None else float(score)


def zmscore(view: View, name: str, members: Iterable[Any]) -> list[float | None]:
    wanted = [_text(member) for member in members]
    held = _some(view, name, ZSET, wanted)
    return [float(held[member]) if member in held else None for member in wanted]


def zincrby(view: View, name: str, amount: float, value: Any) -> float:
    total = (zscore(view, name, value) or 0.0) + float(amount)
    zadd(view, name, {value: total})
    return total


def _ordered(view: View, name: str) -> list[tuple[str, float]]:
    rows = ((member, float(score)) for member, score in _all(view, name, ZSET).items())
    return sorted(rows, key=lambda row: (row[1], row[0].encode()))


def _rows(rows: list[tuple[str, float]], withscores: bool) -> list[Any]:
    return rows if withscores else [member for member, _ in rows]


def zrange(view: View, name: str, start: int, end: int, desc: bool = False, withscores: bool = False) -> list[Any]:
    rows = _ordered(view, name)
    first, stop = _span(len(rows), int(start), int(end))
    return _rows((rows[::-1] if desc else rows)[first:stop], withscores)


def zrevrange(view: View, name: str, start: int, end: int, withscores: bool = False) -> list[Any]:
    return zrange(view, name, start, end, desc=True, withscores=withscores)


def _within(view: View, name: str, low: Any, high: Any) -> list[tuple[str, float]]:
    def edge(raw: Any) -> tuple[float, bool]:
        text = str(raw)
        return float(text.removeprefix("(")), text.startswith("(")

    (bottom, above), (top, below) = edge(low), edge(high)
    return [
        (member, score)
        for member, score in _ordered(view, name)
        if (score > bottom if above else score >= bottom) and (score < top if below else score <= top)
    ]


def _page(rows: list[tuple[str, float]], start: int | None, num: int | None) -> list[tuple[str, float]]:
    if start is None or num is None:
        return rows
    return rows[start : start + num] if num >= 0 else rows[start:]


def zrangebyscore(view: View, name: str, min: Any, max: Any, start: Any = None, num: Any = None, **how: Any) -> Any:
    return _rows(_page(_within(view, name, min, max), start, num), bool(how.get("withscores")))


def zrevrangebyscore(view: View, name: str, max: Any, min: Any, start: Any = None, num: Any = None, **how: Any) -> Any:
    return _rows(_page(_within(view, name, min, max)[::-1], start, num), bool(how.get("withscores")))


def zcount(view: View, name: str, min: Any, max: Any) -> int:
    return len(_within(view, name, min, max))


def zremrangebyscore(view: View, name: str, min: Any, max: Any) -> int:
    return zrem(view, name, *(member for member, _ in _within(view, name, min, max)))


def zremrangebyrank(view: View, name: str, min: int, max: int) -> int:
    return zrem(view, name, *zrange(view, name, min, max))


Id = tuple[float, float]


def _id(text: Any, sequence: float = 0) -> Id:
    """A stream id as numbers; one without a sequence takes the given one, - and + are the two ends."""
    raw = _text(text)
    if raw in "-+":
        return (0, 0) if raw == "-" else (math.inf, math.inf)
    ms, _, number = raw.partition("-")
    return int(ms), int(number) if number else sequence


def xadd(
    view: View,
    name: str,
    fields: Mapping[Any, Any],
    id: str = "*",
    maxlen: int | None = None,
    approximate: bool = True,
) -> str:
    held: Items = view.opened(name, STREAM)
    marks = view.entry(name).marks
    last_ms, last = _id(marks.get("last", "0-0"))
    given = _id(id) if id != "*" else (view.now, 0) if view.now > last_ms else (last_ms, last + 1)
    if given <= (last_ms, last):
        raise StoreRefused("The ID specified in XADD is equal or smaller than the target stream top item")
    marks["last"] = f"{given[0]}-{given[1]}"
    held.append([[marks["last"], {_text(field): _text(value) for field, value in fields.items()}]])
    if maxlen is not None and len(held) - marks.get("gone", 0) > maxlen:
        kept = [row for row in held.cut(0, len(held)) if row[1] is not None] if marks.get("gone") else []
        marks["gone"] = 0
        if kept:
            held.replace(kept[len(kept) - maxlen :])
        else:
            held.keep(len(held) - maxlen, len(held))
    return marks["last"]


def xlen(view: View, name: str) -> int:
    return _size(view, name, STREAM) - int(view.entry(name).marks.get("gone", 0))


def _place(held: Items, wanted: Id) -> int:
    """The index of the first element whose id is not below wanted; a deleted element keeps its id."""
    return bisect.bisect_left(range(len(held)), wanted, key=lambda index: _id(held.cut(index, index + 1)[0][0]))


def _border(text: Any, sequence: float, after: bool) -> Id:
    """The id one end of a range names, without the ( that leaves it out, or the first one after it."""
    ms, number = _id(_text(text).removeprefix("("), sequence)
    return ms, number + after


def _stream(view: View, name: str, low: Any, high: Any, count: int | None, newest: bool) -> list[Any]:
    held: Items | None = view.held(name, STREAM)
    if held is None:
        return []
    start = 0 if low == "-" else _place(held, _border(low, 0, after=_text(low).startswith("(")))
    stop = len(held) if high == "+" else _place(held, _border(high, math.inf, after=not _text(high).startswith("(")))
    found: list[Any] = []
    while start < stop and (count is None or len(found) < count):
        size = stop - start if count is None else count - len(found)
        first, last = (max(stop - size, start), stop) if newest else (start, min(start + size, stop))
        rows = [(row[0], row[1]) for row in held.cut(first, last) if row[1] is not None]
        found += rows[::-1] if newest else rows
        start, stop = (start, first) if newest else (last, stop)
    return found


def xrange(view: View, name: str, min: Any = "-", max: Any = "+", count: int | None = None) -> list[Any]:
    return _stream(view, name, min, max, count, False)


def xrevrange(view: View, name: str, max: Any = "+", min: Any = "-", count: int | None = None) -> list[Any]:
    return _stream(view, name, min, max, count, True)


def xdel(view: View, name: str, *ids: Any) -> int:
    held: Items | None = view.held(name, STREAM)
    if held is None:
        return 0
    gone = 0
    for wanted in map(_id, ids):
        at = _place(held, wanted)
        row = held.cut(at, at + 1)
        if row and _id(row[0][0]) == wanted and row[0][1] is not None:
            view.opened(name, STREAM).change(at, [row[0][0], None])
            gone += 1
    if gone:
        entry = view.entry(name)
        entry.marks["gone"] = int(entry.marks.get("gone", 0)) + gone
        _trim_gone(held, entry)
    return gone


def _trim_gone(held: Items, entry: Entry) -> None:
    """Drop the deleted elements a stream starts with, so a queue that is emptied stays small."""
    size = len(held)
    first = 0
    while first < size and held.cut(first, first + 1)[0][1] is None:
        first += 1
    held.keep(first, size)
    entry.marks["gone"] -= first


COMMANDS: dict[str, Callable[..., Any]] = {
    command.__name__: command
    for command in (
        ping, exists, delete, rename, renamenx, pexpireat, pexpire, expire, expireat, persist, pttl, ttl, pexpiretime,
        get, mget, strlen, setex, psetex, setnx, getdel, incrby, decrby, hset, hsetnx, hincrby, hincrbyfloat, hget, hgetall,
        hkeys, hvals, hlen, hstrlen, hmget, hexists, hdel, rpush, lpush, lrange, lindex, llen, lset, ltrim, lpop, rpop,
        lrem, sadd, srem, smembers, scard, sismember, smismember, zadd, zrem, zcard, zscore, zmscore, zincrby,
        zrange, zrevrange, zrangebyscore, zrevrangebyscore, zcount, zremrangebyscore, zremrangebyrank, xadd, xlen,
        xrange, xrevrange, xdel,
    )
} | {
    "set": put, "type": kind_of, "incr": incrby, "decr": decrby, "unlink": delete, "touch": exists, "time": server_time,
}  # fmt: skip
READS = frozenset(
    "ping time exists touch type pttl ttl pexpiretime get mget strlen hget hgetall hkeys hvals hlen hstrlen hmget hexists lrange "
    "lindex llen smembers scard sismember smismember zcard zscore zrange zrevrange zrangebyscore zrevrangebyscore "
    "zmscore zcount xlen xrange xrevrange".split()
)
NO_KEYS = frozenset({"ping", "time"})
EVERY_ARGUMENT = frozenset({"exists", "touch", "delete", "unlink", "mget", "rename", "renamenx"})
ONE_MEMBER = frozenset({"hget", "hexists", "hstrlen", "hsetnx", "hincrby", "hincrbyfloat"})
MANY_MEMBERS = frozenset({"hmget", "hdel", "sadd", "srem", "sismember", "smismember", "zrem", "zscore", "zmscore"})


def keys_in(name: str, args: tuple[Any, ...], kwargs: Mapping[str, Any]) -> list[str]:
    """The keys one call names."""
    if name in NO_KEYS:
        return []
    if name in EVERY_ARGUMENT:
        return [_text(key) for part in (*args, *kwargs.values()) for key in _listed(part)]
    return [_text(args[0] if args else kwargs["name"])]


def members_in(name: str, args: tuple[Any, ...], kwargs: Mapping[str, Any]) -> list[str]:
    """The members of its key one call reads or changes, as far as its arguments show them."""
    if name in ONE_MEMBER:
        return [_text(member) for member in args[1:2]]
    if name in MANY_MEMBERS:
        return [_text(member) for part in args[1:] for member in _listed(part)]
    if name == "zadd":
        return [_text(member) for member in (args[1] if len(args) > 1 else kwargs["mapping"])]
    if name == "hset":
        mapping: Mapping[Any, Any] = kwargs.get("mapping") or {}
        return [_text(member) for member in (*args[1:2], *mapping) if member is not None]
    return []
