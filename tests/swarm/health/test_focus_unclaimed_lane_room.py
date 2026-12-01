"""A focused claimable task counts toward a focus unclaimed finding only while its lane has a free seat in the tick's
scaling reading."""

import json
from typing import Any

import pytest

from tests.swarm.test_freeze import doc, record, task

SLUG = "sw"


@pytest.fixture
def store() -> Any:
    import fakeredis

    from scripts.swarm.store import RedisStore, SwarmConfig

    found = RedisStore(fakeredis.FakeRedis(decode_responses=True))
    found.create(SwarmConfig(SLUG, "/repo", max_eng=2, max_ci=1))
    return found


def scaling(store: Any, configured: dict[str, int], effective: dict[str, int]) -> None:
    store.redis.set(store.key(SLUG, "quota-capacity"), json.dumps({"configured": configured, "effective": effective}))


def ticks(store: Any, count: int, *more: dict[str, Any]) -> list[Any]:
    from scripts.swarm.health import focus_unclaimed

    ledger = doc(record("phases/p1", "focus"), tasks=[task("t1", lane="review", title="Review the fix"), *more])
    for at in range(count):
        focus_unclaimed.observe(store, SLUG, ledger, 1000 + at)
    return focus_unclaimed.findings(store, SLUG)


@pytest.mark.feature("swarm-focus-unclaimed-lane-room")
def test_a_focused_claimable_task_in_a_full_lane_raises_no_finding(store: Any) -> None:
    from scripts.swarm.health import focus_unclaimed

    scaling(store, {"eng": 2, "review": 3}, {"eng": 3, "review": 3})
    assert ticks(store, 4, task("t2", title="Ship the fix")) == []
    assert focus_unclaimed.read(store, SLUG)["tasks"] == {}


@pytest.mark.feature("swarm-focus-unclaimed-lane-room")
def test_the_same_task_with_a_free_seat_raises_a_finding_after_three_ticks(store: Any) -> None:
    scaling(store, {"eng": 2, "review": 3}, {"eng": 2, "review": 2})
    assert ticks(store, 3) == []
    [found] = ticks(store, 1)
    assert (found.kind, found.subject, found.measure, found.threshold) == ("focus unclaimed", "t1", 4, "three ticks")


@pytest.mark.feature("swarm-focus-unclaimed-lane-room")
def test_no_scaling_reading_leaves_every_lane_a_free_seat(store: Any) -> None:
    [found] = ticks(store, 4)
    assert (found.subject, found.measure) == ("t1", 4)


@pytest.mark.feature("swarm-focus-unclaimed-lane-room")
def test_a_ceiling_with_no_live_count_for_the_lane_leaves_a_free_seat(store: Any) -> None:
    scaling(store, {"eng": 2, "review": 1}, {"eng": 2})
    [found] = ticks(store, 4)
    assert (found.subject, found.measure) == ("t1", 4)


@pytest.mark.feature("swarm-focus-unclaimed-lane-room")
def test_a_reading_with_no_effective_counts_leaves_every_lane_a_free_seat(store: Any) -> None:
    store.redis.set(store.key(SLUG, "quota-capacity"), json.dumps({"configured": {"eng": 2, "review": 3}}))
    [found] = ticks(store, 4)
    assert (found.subject, found.measure) == ("t1", 4)


@pytest.mark.feature("swarm-focus-unclaimed-lane-room")
def test_a_lane_whose_ceiling_is_zero_counts_as_full(store: Any) -> None:
    from scripts.swarm.health import focus_unclaimed

    scaling(store, {"eng": 2, "review": 0}, {"eng": 2, "review": 0})
    assert ticks(store, 4) == []
    assert focus_unclaimed.read(store, SLUG)["tasks"] == {}
