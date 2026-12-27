"""The commands over records against the recorded answers of Redis, with every value small enough to split."""

import gzip
import hashlib
import json
import random
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

RECORDED = Path(__file__).resolve().parents[1] / "fixtures/record_commands_on_redis.json.gz"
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

    def parts_under(self, root: str, beside: str) -> dict[str, bytes]:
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


def _answer(step: Any, call: tuple[Any, ...]) -> Any:
    """What a command answers, in the form the recorded answers of Redis have."""
    from scripts.storage import errors

    name, *args = call
    try:
        found = getattr(step, name)("key", *args)
    except (errors.StoreRefused, errors.BadValue) as error:
        return {"error": next(ours.__name__ for ours in type(error).__mro__ if ours.__module__ == errors.__name__)}
    return _plain(sorted(found) if name in ("hkeys", "hvals", "smembers") else found)


def _plain(found: Any) -> Any:
    return json.loads(json.dumps(found))


def _digest(calls: list[Any]) -> str:
    return hashlib.sha256(repr(calls).encode()).hexdigest()


@contextmanager
def _step(memory: Memory, now: int = NOW) -> Iterator[Any]:
    """The commands of one step over memory, stored when the step ends."""
    from scripts.inbox.record_layout import View
    from scripts.inbox.record_store import Commands

    view = View(memory, now)
    yield Commands(view, lambda calls: [])
    view.flush()


@pytest.fixture(scope="module")
def on_redis() -> dict[str, Any]:
    """The answers fakeredis 2.40.0 gave to the same calls before it left the repository."""
    return json.loads(gzip.decompress(RECORDED.read_bytes()))["cases"]


@pytest.fixture
def small(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.inbox import record_layout

    for name, value in {"INLINE_ITEMS": 3, "STRING_BYTES": 8, "PIECE": 8, "BUCKETS": 4, "DROPPED_AT_ONCE": 2}.items():
        monkeypatch.setattr(record_layout, name, value)


@pytest.mark.feature("swarm-record-store")
@pytest.mark.usefixtures("small")
@pytest.mark.parametrize("seed", range(12))
@pytest.mark.parametrize("kind", KINDS)
def test_random_commands_answer_as_redis_did(on_redis: dict[str, Any], kind: str, seed: int) -> None:
    pick, memory, recorded = random.Random(f"{kind}{seed}"), Memory(), on_redis[f"{kind}{seed}"]
    answers, calls = iter(recorded["answers"]), []
    for ends in recorded["ends"]:
        with _step(memory) as step:
            for _ in range(pick.randint(1, 4)):
                calls.append((_any if pick.random() < 0.06 else KINDS[kind])(pick))
                assert _answer(step, calls[-1]) == next(answers), calls[-1]
        with _step(memory) as step:
            for key, (exists, ttl) in zip(("key", "moved"), ends, strict=True):
                assert step.exists(key) == exists
                assert step.ttl(key) == pytest.approx(ttl, abs=5)
    assert _digest(calls) == recorded["calls"] and len(recorded["ends"]) == 250


@pytest.mark.feature("swarm-record-store")
@pytest.mark.usefixtures("small")
@pytest.mark.parametrize("seed", range(6))
def test_a_stream_answers_as_redis_did(on_redis: dict[str, Any], seed: int) -> None:
    pick, memory, recorded = random.Random(seed), Memory(), on_redis[f"stream{seed}"]
    answers, sent = iter(recorded["answers"]), []
    ids = [f"{number}-1" for number in range(1, 80)]
    for number, given in enumerate(ids):
        some = pick.sample(ids[: number + 1], pick.randint(1, min(3, number + 1)))
        low, high = sorted((pick.choice(ids[: number + 1]), given), key=lambda one: int(one.split("-")[0]))
        limit = {"maxlen": 6, "approximate": False} if pick.random() < 0.3 else {}
        calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = [
            ("xadd", ("key", {"n": number}), {"id": given, **limit}),
            ("xdel", ("key", *some), {}),
            ("xlen", ("key",), {}),
            ("xrange", ("key",), {"min": low, "max": high}),
            ("xrange", ("key",), {"count": 2}),
            ("xrevrange", ("key",), {"max": high, "count": 3}),
            ("xrevrange", ("key",), {"max": f"({high}", "count": 3}),
            ("xrange", ("key",), {"min": f"({low}", "max": f"({high}"}),
        ]
        with _step(memory) as step:
            for name, args, options in calls:
                sent.append((name, args, options))
                assert _plain(getattr(step, name)(*args, **options)) == next(answers), name
    assert _digest(sent) == recorded["calls"]


@pytest.mark.feature("swarm-record-store")
@pytest.mark.usefixtures("small")
def test_the_scores_of_several_members_come_in_their_order_with_none_for_a_missing_one() -> None:
    memory, scores = Memory(), {field: number / 2 for number, field in enumerate(FIELDS)}
    with _step(memory) as step:
        assert step.zmscore("key", ["f1"]) == [None]
        step.zadd("key", scores)
    with _step(memory) as step:
        assert step.zmscore("key", (*reversed(FIELDS), "gone", 7)) == [*reversed(scores.values()), None, None]


@pytest.mark.feature("swarm-record-store")
def test_a_key_past_its_end_is_gone_and_a_rewrite_keeps_the_end() -> None:
    memory = Memory()

    def at(now: int, *calls: tuple[Any, ...]) -> list[Any]:
        with _step(memory, now) as step:
            return [getattr(step, name)(*args) for name, *args in calls]

    at(NOW, ("set", "a", "1"), ("pexpire", "a", 1000), ("hset", "b", "f", "v"), ("expire", "b", 5))
    assert at(NOW + 500, ("incr", "a"), ("pttl", "a"), ("hset", "b", "g", "w"), ("ttl", "b")) == [2, 500, 1, 5]
    assert at(NOW + 1000, ("get", "a"), ("pttl", "a"), ("exists", "a"), ("incr", "a"), ("ttl", "a")) == [
        None, -2, 0, 1, -1,
    ]  # fmt: skip
