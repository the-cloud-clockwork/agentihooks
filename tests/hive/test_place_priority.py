from types import SimpleNamespace

import pytest

from scripts.hive import admission
from tests.hive.test_controller_launch import setup as setup
from tests.store_double import StoreDouble

pytestmark = pytest.mark.feature("seat-priority-hive-order")


@pytest.mark.parametrize("higher", ["master", "slave", "expert"])
@pytest.mark.parametrize("free", [1, 2])
@pytest.mark.feature("seat-priority-hive-order")
def test_native_selection_leaves_one_place_per_waiter_and_uses_spare_room(
    setup: SimpleNamespace, higher: str, free: int
) -> None:
    from scripts import seat_priority as p

    p.remember(setup.store.redis, "hive:remote", p.Request("fixture/first", higher), "full")
    hive = {"id": "remote", "agents": 0, "max_agents": free, "room": free}
    available, refused = setup.launcher._priority_hives("eng", "engineer", {"id": "worker"}, [hive])
    allowed = higher == "expert" or free > 1
    assert available == ([hive] if allowed else [])
    assert (refused is None) is allowed


@pytest.mark.parametrize("higher", ["master", "slave", "expert"])
@pytest.mark.parametrize("free", [1, 2])
@pytest.mark.feature("seat-priority-hive-order")
def test_native_final_reservation_leaves_one_place_per_waiter_and_uses_spare_room(
    setup: SimpleNamespace, higher: str, free: int
) -> None:
    from scripts import seat_priority as p
    from scripts.swarm.profile_choice import ProfileDecision
    from tests.hive.test_controller_launch import write_hive

    write_hive(setup, max_agents=free)
    selected = SimpleNamespace(
        hive="remote", master_placement=None, first=False, profile=ProfileDecision("engineer", "task", "engineer")
    )
    worker = SimpleNamespace(name="worker", lane="eng", task={"id": "worker"})
    p.remember(setup.store.redis, "hive:remote", p.Request("fixture/first", higher), "full")
    refused = setup.launcher.reserve_room(worker, selected)
    allowed = higher == "expert" or free > 1
    assert bool(refused) is not allowed
    assert admission.pending(setup.store.redis, "remote") == int(allowed)


@pytest.mark.feature("seat-priority-hive-order")
def test_atomic_hive_reservation_refuses_a_lower_class_behind_a_waiter() -> None:
    from scripts import seat_priority as p

    redis = StoreDouble()
    p.remember(redis, "hive:remote", p.Request("fixture/master", "master"), "full")
    assert admission.reserve(redis, "remote", p.Request("fixture/worker", "eng"), 1) == (False, 0)
    assert admission.reserve(redis, "remote", p.Request("fixture/expert", "expert"), 1) == (False, 0)
    assert admission.reserve(redis, "remote", p.Request("fixture/master", "master"), 1) == (True, 0)


@pytest.mark.feature("seat-priority-hive-order")
def test_final_reservation_rechecks_a_higher_waiter_after_selection(setup: SimpleNamespace) -> None:
    from scripts import seat_priority as p
    from scripts.swarm.profile_choice import ProfileDecision
    from tests.hive.test_controller_launch import write_hive

    write_hive(setup, max_agents=1)
    selected = SimpleNamespace(
        hive="remote", master_placement=None, first=False, profile=ProfileDecision("engineer", "task", "engineer")
    )
    worker = SimpleNamespace(name="worker", lane="eng", task={"id": "worker"})
    p.remember(setup.store.redis, "hive:remote", p.Request("fixture/master", "master"), "full")
    assert "master" in setup.launcher.reserve_room(worker, selected)
    assert admission.pending(setup.store.redis, "remote") == 0


@pytest.mark.feature("seat-priority-hive-order")
def test_a_higher_wait_on_one_hive_does_not_consume_another_hives_place() -> None:
    from scripts import seat_priority as p

    redis = StoreDouble()
    p.remember(redis, "hive:one", p.Request("fixture/expert", "expert"), "full")
    assert admission.reserve(redis, "two", p.Request("fixture/worker", "eng"), 1) == (True, 0)


@pytest.mark.feature("seat-priority-hive-order")
def test_releasing_the_launch_removes_its_priority_wait() -> None:
    from scripts import seat_priority as p

    redis = StoreDouble()
    request = p.Request("fixture/expert", "expert")
    p.remember(redis, "hive:remote", request, "full")
    admission.release(redis, "remote", request.member)
    assert p.check(redis, p.Request("fixture/worker", "eng"), p.Room("hive:remote", 2, 0)).allowed


@pytest.mark.feature("seat-priority-hive-order")
def test_selection_refuses_a_lower_class_before_it_chooses_an_account(setup: SimpleNamespace) -> None:
    from scripts import seat_priority as p
    from scripts.hive import placement
    from tests.hive.test_controller_launch import write_hive

    write_hive(setup, max_agents=1)
    p.remember(setup.store.redis, "hive:remote", p.Request("fixture/master", "master"), "full")
    found = setup.launcher.select(setup.config, "eng", {"id": "worker"})
    assert isinstance(found, placement.Wait)
    assert "master" in found.reason


@pytest.mark.feature("seat-priority-hive-order")
def test_a_pending_logical_seat_wait_survives_release_of_one_failed_attempt() -> None:
    from scripts import seat_priority as p

    redis = StoreDouble()
    request = p.Request("fixture/old-attempt", "master", owner="fixture/lineage")
    p.remember(redis, "hive:remote", request, "full")
    admission.release(redis, "remote", request.member)
    retry = p.Request("fixture/new-attempt", "master", owner="fixture/lineage")
    assert p.check(redis, retry, p.Room("hive:remote", 2, 0)).allowed
    assert not p.check(redis, p.Request("fixture/worker", "eng"), p.Room("hive:remote", 2, 1)).allowed
    p.forget(redis, "hive:remote", request.owner)
    assert p.check(redis, p.Request("fixture/worker", "eng"), p.Room("hive:remote", 2, 0)).allowed


@pytest.mark.feature("seat-priority-hive-order")
def test_a_live_acknowledgement_clears_the_logical_place_wait(setup: SimpleNamespace) -> None:
    from scripts import seat_priority as p
    from tests.hive.test_controller_launch import live_order

    _, order, ack = live_order(setup, "subscription")
    request = p.Request(f"fixture/{order.execution_id}", "expert", owner=f"fixture/{order.task}")
    p.remember(setup.store.redis, f"hive:{order.hive}", request, "full")
    setup.launcher.complete(order, ack)
    assert p.check(setup.store.redis, p.Request("fixture/worker", "eng"), p.Room(f"hive:{order.hive}", 2, 0)).allowed


@pytest.mark.feature("seat-priority-hive-order")
def test_a_numbered_master_reservation_obeys_the_operator_hive_cap(setup: SimpleNamespace) -> None:
    from tests.hive.test_controller_launch import write_hive

    write_hive(setup, max_agents=0)
    selected = SimpleNamespace(hive="remote", master_placement=object(), first=False)
    master = SimpleNamespace(name="master", lane="master", task={"id": "master-2", "seat": "master-2@fixture"})
    assert setup.launcher.reserve_room(master, selected)
    assert admission.pending(setup.store.redis, "remote") == 0


@pytest.mark.feature("one-kept-place-per-waiting-seat")
@pytest.mark.parametrize(("taken", "experts", "allowed"), [(10, 1, True), (19, 1, True), (18, 2, True), (20, 2, False)])
def test_each_waiting_expert_keeps_only_one_of_twenty_places(taken: int, experts: int, allowed: bool) -> None:
    from scripts import seat_priority as p

    redis = StoreDouble()
    for index in range(experts):
        p.remember(redis, "swarm:fixture", p.Request(f"fixture/expert-{index}", "expert"), "full")
    room = p.Room("swarm:fixture", 20, taken)
    assert p.check(redis, p.Request("fixture/worker", "eng"), room).allowed is allowed
    assert p.check(redis, p.Request("fixture/expert-0", "expert"), room).allowed is allowed


@pytest.mark.feature("one-kept-place-per-waiting-seat")
def test_supplied_and_stored_waits_of_one_seat_keep_one_place() -> None:
    from scripts import seat_priority as p

    redis = StoreDouble()
    first = p.Request("fixture/attempt-one", "expert", owner="fixture/lineage")
    retry = p.Request("fixture/attempt-two", "expert", owner=first.owner)
    p.remember(redis, "hive:remote", first, "full")
    room = p.Room("hive:remote", 20, 18, waits=(p.Wait(retry, 1, "full"),))
    assert p.check(redis, p.Request("fixture/worker", "eng"), room).allowed
