import base64
import json
from typing import Any

import pytest

from scripts.events.bus import StateConflict, StateEntry
from scripts.events.redis_state import AtomicStateStore, RedisStateStore

pytestmark = pytest.mark.unit


def project(value: bytes) -> bytes:
    return b"view:" + value


def present(entry: StateEntry | None) -> StateEntry:
    assert entry is not None
    return entry


def projected(states: RedisStateStore, key: str) -> StateEntry:
    return present(states.get_projection(key))


@pytest.mark.parametrize("store_type", [RedisStateStore, AtomicStateStore])
def test_projection_and_document_commit_at_the_same_revision(store_type: type[RedisStateStore]) -> None:
    from fakeredis import FakeRedis

    states = store_type(FakeRedis(decode_responses=True), "probe", projection=project)
    first = states.create("one", b"first")
    assert present(states.get("one")).value == b"first"
    assert projected(states, "one").value == b"view:first"
    assert projected(states, "one").revision == first
    assert projected(states, "one").key == "one"
    second = states.update("one", b"second", first)
    assert present(states.get("one")).value == b"second"
    assert projected(states, "one").value == b"view:second"
    assert projected(states, "one").revision == second
    with pytest.raises(StateConflict):
        states.update("one", b"refused", first)
    assert projected(states, "one").value == b"view:second"
    assert states.get_projection("missing") is None


@pytest.mark.parametrize("store_type", [RedisStateStore, AtomicStateStore])
def test_an_unprojected_write_invalidates_only_its_own_projection(store_type: type[RedisStateStore]) -> None:
    from fakeredis import FakeRedis

    redis = FakeRedis(decode_responses=True)
    states = store_type(redis, "probe", projection=project)
    first = states.create("one", b"first")
    states.create("two", b"other")
    store_type(redis, "probe").update("one", b"new", first)
    assert states.get_projection("one") is None
    assert projected(states, "two").value == b"view:other"
    assert present(states.get("one")).value == b"new"


@pytest.mark.parametrize("store_type", [RedisStateStore, AtomicStateStore])
def test_an_older_writer_invalidates_views_until_a_new_writer_clears_them(store_type: type[RedisStateStore]) -> None:
    from fakeredis import FakeRedis

    redis = FakeRedis(decode_responses=True)
    states = store_type(redis, "probe", projection=project)
    states.create("one", b"first")
    other = states.create("two", b"other")
    assert projected(states, "one").value == b"view:first"
    assert projected(states, "two").value == b"view:other"
    revision = redis.incr(states._revision)
    row = json.dumps({"revision": revision, "value": base64.b64encode(b"old writer").decode()})
    redis.hset(states._current, "one", row)
    assert states.get_projection("one") is None
    assert states.get_projection("two") is None
    states.update("two", b"fresh", other)
    assert states.get_projection("one") is None
    assert projected(states, "two").value == b"view:fresh"
    assert present(states.get("one")).value == b"old writer"


class Counting:
    def __init__(self, redis: Any) -> None:
        self.redis = redis
        self.pipelines = 0
        self.direct: list[str] = []

    def pipeline(self) -> Any:
        self.pipelines += 1
        return self.redis.pipeline()

    def __getattr__(self, name: str) -> Any:
        found = getattr(self.redis, name)
        self.direct.append(name)
        return found


@pytest.mark.parametrize("store_type", [RedisStateStore, AtomicStateStore])
def test_a_lost_watch_keeps_every_other_projection_in_use(store_type: type[RedisStateStore]) -> None:
    from fakeredis import FakeRedis

    redis = FakeRedis(decode_responses=True)
    rival = store_type(redis, "probe", projection=project)
    rival.create("two", b"other")
    third = rival.create("three", b"kept")
    raced: list[int] = []

    def racing(value: bytes) -> bytes:
        if not raced:
            raced.append(rival.update("three", b"raced", third))
        return project(value)

    states = store_type(redis, "probe", projection=racing)
    first = states.create("one", b"first")
    assert raced
    assert first > raced[0]
    assert projected(states, "two").value == b"view:other"
    assert projected(states, "three").value == b"view:raced"
    assert projected(states, "one").value == b"view:first"
    assert redis.get(states._revision) == redis.get(states._published) == str(first)


@pytest.mark.parametrize("store_type", [RedisStateStore, AtomicStateStore])
def test_a_write_raises_its_revision_inside_its_one_transaction(store_type: type[RedisStateStore]) -> None:
    from fakeredis import FakeRedis

    redis = Counting(FakeRedis(decode_responses=True))
    states = store_type(redis, "probe", projection=project)
    first = states.create("one", b"first")
    second = states.update("one", b"second", first)
    assert second == first + 1
    assert redis.pipelines == (2 if store_type is RedisStateStore else 0)
    assert redis.direct == ([] if store_type is RedisStateStore else ["eval", "eval"])
    assert projected(states, "one").revision == second
