import json
from contextvars import copy_context
from typing import Any
from unittest.mock import patch

import pytest

from scripts.swarm import timing
from scripts.swarm.store import RedisStore
from scripts.tick import pool

pytestmark = pytest.mark.unit


@pytest.fixture
def store() -> RedisStore:
    import fakeredis

    return RedisStore(fakeredis.FakeRedis(decode_responses=True))


def small(value: int) -> int:
    return value


def stored(store: RedisStore, slug: str = "sw") -> list[dict[str, Any]]:
    return [json.loads(fields["record"]) for _, fields in store.redis.xrange(store.key(slug, "tick:steps"))]


@pytest.mark.feature("nested-step-records-one-write")
def test_the_timed_calls_inside_a_step_are_stored_in_one_write_with_it(
    store: RedisStore, capsys: pytest.CaptureFixture[str]
) -> None:
    def work() -> list[int]:
        return [timing.timed(small, number) for number in range(30)]

    with (
        patch.object(store.redis, "xadd", wraps=store.redis.xadd) as alone,
        patch.object(store.redis, "pipeline", wraps=store.redis.pipeline) as together,
        timing.tick("sw", store),
    ):
        assert timing.within(60.0, work, name="work") == list(range(30))
    assert (alone.call_count, together.call_count) == (0, 1)
    rows = stored(store)
    assert [row["step"] for row in rows] == [timing.named(small)] * 30 + ["work"]
    journal = [json.loads(line) for line in capsys.readouterr().err.splitlines()]
    assert rows == [row for row in journal if row["phase"] == "finished"]
    assert store.redis.llen(store.key("sw", f"{timing.WALLS}work")) == 1


@pytest.mark.feature("nested-step-records-one-write")
def test_timed_calls_of_deeper_and_fanned_out_work_are_stored_with_the_step_around_them(store: RedisStore) -> None:
    def deeper(value: int) -> int:
        return timing.timed(small, value)

    def work() -> list[int]:
        return list(pool.fan_out(lambda value: timing.timed(deeper, value), [1, 2, 3]))

    with timing.tick("sw", store), pool.running(workers=3, critical_s=30.0, slow_s=30.0):
        assert timing.call(work) == [1, 2, 3]
    names = [row["step"] for row in stored(store)]
    assert sorted(names[:-1]) == sorted([timing.named(small), timing.named(deeper)] * 3)
    assert names[-1] == timing.named(work)


@pytest.mark.feature("nested-step-records-one-write")
def test_a_timed_call_that_ends_after_its_step_or_has_none_is_stored_by_itself(store: RedisStore) -> None:
    with timing.tick("sw", store):
        with timing.step("work"):
            late = copy_context()
        assert [row["step"] for row in stored(store)] == ["work"]
        assert late.run(timing.timed, small, 1) == 1
        assert timing.timed(small, 2) == 2
    assert [row["step"] for row in stored(store)] == ["work", timing.named(small), timing.named(small)]


@pytest.mark.feature("nested-step-records-one-write")
def test_a_timed_call_of_another_swarm_is_stored_under_its_own(store: RedisStore) -> None:
    with timing.tick("sw", store), timing.step("work"), timing.tick("other", store):
        timing.timed(small, 1)
    assert [row["step"] for row in stored(store, "other")] == [timing.named(small)]
    assert [row["step"] for row in stored(store)] == ["work"]


@pytest.mark.feature("nested-step-records-one-write")
def test_a_step_that_failed_stores_the_timed_calls_it_made(store: RedisStore) -> None:
    def work() -> None:
        timing.timed(small, 1)
        raise ValueError("private message")

    with timing.tick("sw", store), pytest.raises(ValueError, match="private message"):
        timing.call(work)
    assert [(row["step"], row["outcome"]) for row in stored(store)] == [
        (timing.named(small), "success"),
        (timing.named(work), "error"),
    ]
