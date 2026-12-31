from types import SimpleNamespace

import pytest

from tests.store_double import StoreDouble

pytestmark = pytest.mark.feature("seat-priority-hive-order")


def policy() -> SimpleNamespace:
    from scripts import seat_priority

    return SimpleNamespace(**vars(seat_priority))


@pytest.mark.parametrize(
    ("higher", "lower"),
    [("master", "expert"), ("master", "slave"), ("expert", "slave"), ("expert", "eng"), ("slave", "eng")],
)
@pytest.mark.feature("seat-priority-hive-order")
def test_waiting_master_and_slave_priority_keeps_the_expert_reservation_exception(higher: str, lower: str) -> None:
    p = policy()
    waiting = p.Wait(p.Request("first", higher), 10, "no free place")
    room = p.Room("hive:one", 3, 2, waits=(waiting,))
    found = p.decide(p.Request("second", lower), room)
    assert found.allowed is (higher == "expert")
    if higher != "expert":
        assert higher in found.reason


@pytest.mark.parametrize("lane", ["master", "expert", "slave", "eng"])
@pytest.mark.feature("seat-priority-hive-order")
def test_priority_never_opens_a_place_past_the_operator_cap(lane: str) -> None:
    p = policy()
    found = p.decide(p.Request("next", lane), p.Room("hive:one", 2, 2))
    assert not found.allowed
    assert "2 of 2" in found.reason


@pytest.mark.feature("seat-priority-hive-order")
@pytest.mark.parametrize("higher", ["master", "expert"])
def test_a_workstation_slave_waits_for_a_master_and_not_a_waiting_expert(higher: str) -> None:
    p = policy()
    waiting = p.Wait(p.Request("first", higher), 10, "no free place")
    found = p.decide(p.Request("slave", "slave"), p.Room("hive:root", 2, 2, waits=(waiting,)))
    assert found.allowed is (higher == "expert")
    if higher != "expert":
        assert higher in found.reason


@pytest.mark.feature("seat-priority-hive-order")
def test_a_workstation_slave_exception_keeps_its_count_for_the_next_worker() -> None:
    p = policy()
    room = p.Room("hive:root", 2, 2)
    assert p.decide(p.Request("slave", "slave"), room).allowed
    found = p.decide(p.Request("worker", "eng"), p.Room("hive:root", 2, 3))
    assert not found.allowed
    assert "3 of 2" in found.reason


@pytest.mark.feature("seat-priority-hive-order")
@pytest.mark.parametrize("lane", ["master", "expert", "eng"])
def test_the_workstation_cap_still_applies_to_every_other_class(lane: str) -> None:
    p = policy()
    assert not p.decide(p.Request("next", lane), p.Room("hive:root", 2, 2)).allowed


@pytest.mark.feature("seat-priority-hive-order")
def test_a_request_receives_credit_for_only_its_own_reservation() -> None:
    p = policy()
    request = p.Request("next", "expert")
    assert p.decide(request, p.Room("hive:one", 2, 2, own=1)).allowed
    assert not p.decide(request, p.Room("hive:one", 2, 3, own=1)).allowed


@pytest.mark.feature("seat-priority-hive-order")
def test_an_equal_class_or_a_higher_class_can_take_the_place() -> None:
    p = policy()
    waiting = p.Wait(p.Request("first", "expert"), 10, "full")
    room = p.Room("hive:one", 2, 0, waits=(waiting,))
    assert p.decide(p.Request("peer", "expert"), room).allowed
    assert p.decide(p.Request("front", "master"), room).allowed


@pytest.mark.feature("seat-priority-hive-order")
def test_the_canonical_classifier_receives_only_lane_and_profile(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts import seat_priority

    calls: list[tuple[str, str]] = []

    def classified(lane: str, profile: str) -> str:
        calls.append((lane, profile))
        return "expert" if profile == "evaluation" else "engineer"

    monkeypatch.setattr(seat_priority, "of_agent", classified)
    wait = seat_priority.Wait(seat_priority.Request("first", "plan", "evaluation"), 1, "full")
    result = seat_priority.decide(
        seat_priority.Request("expert in task text", "eng", "engineer"),
        seat_priority.Room("hive:one", 2, 1, waits=(wait,)),
    )
    assert result.allowed
    assert ("plan", "evaluation") in calls
    assert ("eng", "engineer") in calls


@pytest.mark.feature("seat-priority-hive-order")
def test_a_named_hive_refuses_every_other_destination() -> None:
    p = policy()
    request = p.Request("expert", "expert", hive="one")
    assert p.decide(request, p.Room("hive:one", 1, 0)).allowed
    assert not p.decide(request, p.Room("hive:two", 1, 0)).allowed


@pytest.mark.feature("seat-priority-hive-order")
def test_resource_waits_are_durable_isolated_and_explicitly_released() -> None:
    p = policy()
    redis = StoreDouble()
    request = p.Request("first", "master")
    p.remember(redis, "hive:one", request, "full")
    worker = p.Request("second", "eng")
    assert not p.check(redis, worker, p.Room("hive:one", 2, 1)).allowed
    assert p.check(redis, worker, p.Room("hive:two", 2, 0)).allowed
    p.forget(redis, "hive:one", request.member)
    assert p.check(redis, worker, p.Room("hive:one", 2, 0)).allowed


@pytest.mark.feature("seat-priority-hive-order")
def test_successful_selection_does_not_clear_a_wait_before_a_launch_is_seated() -> None:
    p = policy()
    redis = StoreDouble()
    request = p.Request("first", "master")
    p.remember(redis, "hive:one", request, "full")
    assert p.check(redis, request, p.Room("hive:one", 2, 0)).allowed
    assert not p.check(redis, p.Request("second", "eng"), p.Room("hive:one", 2, 1)).allowed
