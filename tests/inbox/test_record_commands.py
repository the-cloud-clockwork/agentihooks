"""The commands over records against the same commands on Redis, with every value small enough to split."""

import random
from collections.abc import Mapping
from typing import Any

import fakeredis
import pytest
from redis.exceptions import DataError, ResponseError

from scripts.inbox import record_commands, record_layout
from scripts.inbox.record_layout import View
from scripts.inbox.record_store import Commands

NOW = 1_800_000_000_000
FIELDS = [f"f{number}" for number in range(9)] + ["with.dot", "a:b", "ü", ""]
WORDS = ["", "x", "7", "a much longer value than one piece holds", "ü" * 20]


class Memory:
    """The records of a store kept in a dict: a step reads what the last one stored."""

    def __init__(self) -> None:
        self.held: dict[str, bytes] = {}

    def get(self, key: str) -> bytes | None:
        return self.held.get(key)

    def put(self, key: str, value: bytes, life_s: int = 0, notes: Mapping[str, str] | None = None) -> None:
        self.held[key] = value

    def drop(self, key: str) -> None:
        self.held.pop(key, None)

    def parts(self, names: list[str]) -> dict[str, bytes]:
        return {name: self.held[name] for name in names if name in self.held}

    def parts_under(self, root: str) -> dict[str, bytes]:
        return {name: value for name, value in self.held.items() if name.startswith(f"{root}.")}

    def put_part(self, name: str, value: bytes | None, fresh: bool) -> None:
        if value is None:
            self.held.pop(name, None)
        else:
            self.held[name] = value


def _hash(pick: random.Random) -> tuple[Any, ...]:
    field, word = pick.choice(FIELDS), pick.choice(WORDS)
    some = pick.sample(FIELDS, pick.randint(1, 6))
    return pick.choice(
        [
            ("hset", field, word), ("hset", field, word), ("hsetnx", field, word), ("hget", field), ("hgetall",),
            ("hmget", some), ("hdel", *some), ("hexists", field), ("hlen",), ("hkeys",), ("hvals",),
            ("hstrlen", field), ("hincrby", "count", pick.randint(-3, 9)),
        ]
    )  # fmt: skip


def _list(pick: random.Random) -> tuple[Any, ...]:
    words, at, to = pick.sample(WORDS, pick.randint(1, 4)), pick.randint(-9, 9), pick.randint(-9, 9)
    return pick.choice(
        [
            ("rpush", *words), ("rpush", *words), ("lpush", *words), ("lrange", at, to), ("lrange", 0, -1), ("llen",),
            ("lindex", at), ("lset", at, words[0]), ("ltrim", pick.randint(-9, 2), -1), ("lpop",), ("rpop",),
            ("lrem", pick.randint(-2, 2), words[0]),
        ]
    )  # fmt: skip


def _set(pick: random.Random) -> tuple[Any, ...]:
    some = pick.sample(FIELDS, pick.randint(1, 5))
    return pick.choice(
        [("sadd", *some), ("sadd", *some), ("srem", *some), ("smembers",), ("scard",), ("sismember", some[0]),
         ("smismember", some)]
    )  # fmt: skip


def _zset(pick: random.Random) -> tuple[Any, ...]:
    some = {field: pick.randint(-5, 5) / 2 for field in pick.sample(FIELDS, pick.randint(1, 5))}
    low, high = pick.choice(["-inf", "(0", -1]), pick.choice(["+inf", "(2", 1])
    return pick.choice(
        [
            ("zadd", some), ("zadd", some), ("zrem", *some), ("zcard",), ("zscore", next(iter(some))),
            ("zrange", pick.randint(-6, 6), pick.randint(-6, 6)), ("zrevrange", 0, -1), ("zrangebyscore", low, high),
            ("zrevrangebyscore", high, low), ("zcount", low, high), ("zremrangebyscore", low, "(-1"),
            ("zremrangebyrank", 0, pick.randint(-9, 1)),
        ]
    )  # fmt: skip


def _string(pick: random.Random) -> tuple[Any, ...]:
    return pick.choice(
        [("set", pick.choice(WORDS)), ("get",), ("incr",), ("decr",), ("getdel",), ("strlen",), ("setex", 50, "9")]
    )


def _any(pick: random.Random) -> tuple[Any, ...]:
    return pick.choice(
        [("exists",), ("type",), ("delete",), ("expire", 90), ("persist",), ("rename", "moved"), ("renamenx", "moved")]
    )


KINDS = {"hash": _hash, "list": _list, "set": _set, "zset": _zset, "string": _string}


def _answer(redis: Any, call: tuple[Any, ...]) -> Any:
    name, *args = call
    try:
        found = getattr(redis, name)("key", *args)
    except (ResponseError, DataError) as error:
        return type(error)
    return sorted(found) if name in ("hkeys", "hvals", "smembers") else found


@pytest.fixture
def small(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in {"INLINE_ITEMS": 3, "STRING_BYTES": 8, "PIECE": 8, "BUCKETS": 4, "DROPPED_AT_ONCE": 2}.items():
        monkeypatch.setattr(record_layout, name, value)


@pytest.mark.usefixtures("small")
@pytest.mark.parametrize("seed", range(12))
@pytest.mark.parametrize("kind", KINDS)
def test_random_commands_answer_as_redis_does(kind: str, seed: int) -> None:
    pick, redis, memory = random.Random(f"{kind}{seed}"), fakeredis.FakeRedis(decode_responses=True), Memory()
    for _ in range(250):
        view = View(memory, NOW)
        for _ in range(pick.randint(1, 4)):
            call = (_any if pick.random() < 0.06 else KINDS[kind])(pick)
            assert _answer(Commands(view), call) == _answer(redis, call), call
        view.flush()
        view = View(memory, NOW)
        for key in ("key", "moved"):
            assert record_commands.exists(view, key) == redis.exists(key)
            assert record_commands.ttl(view, key) == pytest.approx(redis.ttl(key), abs=5)


@pytest.mark.usefixtures("small")
@pytest.mark.parametrize("seed", range(6))
def test_a_stream_answers_as_redis_does(seed: int) -> None:
    pick, redis, memory = random.Random(seed), fakeredis.FakeRedis(decode_responses=True), Memory()
    ids = [f"{number}-1" for number in range(1, 80)]
    for number, given in enumerate(ids):
        view = View(memory, NOW)
        some = pick.sample(ids[: number + 1], pick.randint(1, min(3, number + 1)))
        low, high = sorted((pick.choice(ids[: number + 1]), given), key=lambda one: int(one.split("-")[0]))
        limit = {"maxlen": 6, "approximate": False} if pick.random() < 0.3 else {}
        for call in (
            ("xadd", ("key", {"n": number}), {"id": given, **limit}),
            ("xdel", ("key", *some), {}),
            ("xlen", ("key",), {}),
            ("xrange", ("key",), {"min": low, "max": high}),
            ("xrange", ("key",), {"count": 2}),
            ("xrevrange", ("key",), {"max": high, "count": 3}),
        ):
            name, args, options = call
            assert getattr(Commands(view), name)(*args, **options) == getattr(redis, name)(*args, **options), call
        view.flush()


def test_a_key_past_its_end_is_gone_and_a_rewrite_keeps_the_end() -> None:
    memory = Memory()

    def at(now: int, *calls: tuple[Any, ...]) -> list[Any]:
        view = View(memory, now)
        answers = [getattr(Commands(view), name)(*args) for name, *args in calls]
        view.flush()
        return answers

    at(NOW, ("set", "a", "1"), ("pexpire", "a", 1000), ("hset", "b", "f", "v"), ("expire", "b", 5))
    assert at(NOW + 500, ("incr", "a"), ("pttl", "a"), ("hset", "b", "g", "w"), ("ttl", "b")) == [2, 500, 1, 5]
    assert at(NOW + 1000, ("get", "a"), ("pttl", "a"), ("exists", "a"), ("incr", "a"), ("ttl", "a")) == [
        None, -2, 0, 1, -1,
    ]  # fmt: skip


def test_every_command_that_only_reads_is_known() -> None:
    assert record_commands.READS <= record_commands.COMMANDS.keys()
    assert record_commands.NO_KEYS <= record_commands.READS
