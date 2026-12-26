"""A hive spoke leaves the offers of a full lane in the queue and takes only the ones a place was left to."""

from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.hive import admission, lane_places, lanes, registry
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from tests.hive.test_spoke import live_readiness as live_readiness
from tests.hive.test_spoke import rig as rig

SLUG = "rig"


@pytest.fixture
def store() -> Any:
    from tests.store_double import StoreDouble

    found = RedisStore(StoreDouble())
    found.create(SwarmConfig(SLUG, "/repo", 1, 1, engine="events", scaling="manual"))
    yield found
    found.redis.close()


def seated(store: Any, lane: str, task: str, state: str = "working") -> str:
    name = store.next_name(SLUG, lane)
    record = AgentRecord(name, lane, task, seat=f"{lane}-1@{SLUG}", started_at=1, hive="hive-b")
    store.put_agent(SLUG, replace(store.start_execution(SLUG, record), state=state))
    return name


def wired(rig: Any, store: Any) -> None:
    """Gives the rig's spoke the lane count a hive gives the spokes it builds."""
    count = lanes.HiveCount(store, "hive-a")
    rig.spoke.config = replace(rig.config, places=lambda: count.places(SLUG, "eng"))
    rig.renew = count.renew


@pytest.mark.feature("hive-take-lane-cap")
@pytest.mark.parametrize("state", ["working", "starting"])
def test_a_spoke_takes_no_offer_of_a_full_lane_until_an_agent_ends(rig: Any, store: Any, state: str) -> None:
    name = seated(store, "eng", "other", state)
    wired(rig, store)

    assert rig.spoke.poll() == "held"
    rig.tasks.request.assert_not_called()

    store.drop_agent(SLUG, name)
    rig.renew()
    assert rig.spoke.poll() == "started"


@pytest.mark.feature("hive-take-lane-cap")
def test_a_full_ci_lane_leaves_the_engineer_spoke_its_offers(rig: Any, store: Any) -> None:
    seated(store, "ci", "other")
    wired(rig, store)

    assert rig.spoke.poll() == "started"


@pytest.mark.feature("hive-take-lane-cap")
@pytest.mark.parametrize("left, outcome", [("task-a", "started"), ("task-b", "empty")])
def test_a_full_lane_with_a_left_place_takes_only_the_offer_it_was_left_to(
    rig: Any, store: Any, left: str, outcome: str
) -> None:
    name = seated(store, "eng", left)
    now = datetime.fromtimestamp(registry.wall_ms() / 1000, UTC).isoformat()
    store.put_handoff(SLUG, left, "text", envelope={"agent": name, "reason": "recycle", "time": now})
    store.drop_agent(SLUG, name)
    wired(rig, store)

    assert rig.spoke.poll() == outcome
    assert rig.tasks.request.called is (outcome == "started")


@pytest.mark.feature("hive-take-lane-cap")
def test_an_offer_the_hub_holds_for_its_lane_goes_back_with_its_delivery_unspent(rig: Any) -> None:
    rig.tasks.request.side_effect = admission.Held("30 of 30 ci agents", 5_000)
    rig.spoke.clock = lambda: rig.clock.now

    for _ in range(rig.config.policy.max_deliver + 2):
        assert rig.spoke.poll() == "held"
        rig.clock.now += 60_000

    delivery = rig.queue.take(0)
    assert delivery is not None
    assert delivery.attempt == 1
    rig.tasks.reopen.assert_not_called()


@pytest.mark.feature("hive-take-lane-cap")
def test_a_store_without_records_reads_no_ceiling_and_holds_by_the_configured_cap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(lane_places, "HOLDS", True)
    config = SwarmConfig(SLUG, "/repo", 1, 1, engine="events")
    agents = [AgentRecord("one", "eng", "other", seat="eng-1@rig", hive="hive-b")]
    plain = SimpleNamespace(slugs=lambda: [SLUG], config=lambda _slug: config, agents=lambda _slug: agents)
    bus = Mock()
    bus.for_swarm.return_value = bus

    first, second = lanes.spokes(plain, bus, Mock(), "hive-a", ("eng", "ci"), {})

    assert first.config.places is not None and second.config.places is not None
    assert first.config.places().refusal() == "1 of 1 eng agents"
    assert second.config.places().refusal() == ""

    monkeypatch.setattr(lane_places, "HOLDS", False)
    [uncounted] = lanes.spokes(plain, bus, Mock(), "hive-a", ("eng",), {})
    assert uncounted.config.places is None
