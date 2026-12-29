from collections.abc import Callable
from typing import Any, cast

import pytest

from tests.store_double import StoreDouble


@pytest.fixture(params=["hive", "successor", "account", "launch", "local", "local-successor"])
def grant(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Callable[[Any, int], bool]:
    from scripts.events.bus import Bus
    from scripts.events.config import BusConfig
    from scripts.events.memory import open_bus
    from scripts.hive import account_slots, admission
    from scripts.routing.reservation import LaunchSlots
    from scripts.swarm import local_slots
    from scripts.swarm.store import RedisStore, SwarmConfig

    redis = StoreDouble()
    store = RedisStore(redis)
    store.create(SwarmConfig("proof", "agentihooks", 4, 4))
    monkeypatch.setattr(local_slots, "live", lambda: set())
    bus = open_bus(BusConfig())
    report: dict[str, Any] = {"slots": [{"harness": "claude", "account": "a", "cap": 1}], "sessions": {"claude:a": 0}}
    slots = account_slots.Slots(cast(Bus, bus), "root", lambda: report)
    launcher = LaunchSlots(redis)

    def call(agent: Any, maximum: int) -> bool:
        member = f"{agent.slug}/{agent.name}"
        if request.param == "hive":
            return admission.reserve(redis, "root", member, maximum, request=agent)[0]
        if request.param == "successor":
            return admission.reserve_successor(redis, "root", member, maximum, request=agent) is not None
        if request.param == "account":
            report["slots"][0]["cap"] = maximum
            return slots.take(member, "claude", "a", request=agent) == "a"
        if request.param == "launch":
            return launcher.reserve_reading("claude:a", member, maximum, 1000, request=agent).accepted
        if request.param == "local":
            return local_slots.claim(store, "root", "proof", agent.name, agent, maximum) < maximum
        successor = local_slots.Successor(
            "root",
            "proof",
            agent.name,
            maximum,
            lane=agent.lane,
            profile=agent.profile,
            required_hive=agent.required_hive,
        )
        return local_slots.claim_successor(store, successor) < maximum

    request.addfinalizer(bus.close)
    return call


@pytest.mark.feature("seat-priority-one-order")
def test_each_grant_holds_lower_successors_behind_a_waiting_expert(grant: Callable[[Any, int], bool]) -> None:
    from scripts.seat_priority import Request

    assert not grant(Request("proof", "expert-seat", "expert"), 0)
    assert not grant(Request("proof", "worker-next", "eng", predecessor="worker-old"), 1)
    assert grant(Request("proof", "master-seat", "master"), 1)


@pytest.mark.feature("seat-priority-one-order")
@pytest.mark.parametrize("lane", ["master", "expert", "slave", "eng"])
def test_each_grant_preserves_hard_caps_and_repeated_self_identity(
    grant: Callable[[Any, int], bool], lane: str
) -> None:
    from scripts.seat_priority import Request

    agent = Request("proof", "same-launch", lane)
    assert grant(agent, 1)
    assert grant(agent, 1)
    assert not grant(Request("proof", "another-launch", lane), 1)


@pytest.mark.feature("seat-priority-one-order")
def test_each_grant_refuses_a_lineage_on_the_wrong_hive(grant: Callable[[Any, int], bool]) -> None:
    from scripts.seat_priority import Request

    assert not grant(Request("proof", "expert-seat", "expert", hive="root", required_hive="other"), 30)
