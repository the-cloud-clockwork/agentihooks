from types import SimpleNamespace

import pytest

from scripts.hive import admission
from tests.hive.test_controller_launch import setup as setup
from tests.store_double import StoreDouble

pytestmark = pytest.mark.feature("seat-priority-hive-order")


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

    p.remember(setup.store.redis, "hive:remote", p.Request("fixture/master", "master"), "full")
    found = setup.launcher.select(setup.config, "eng", {"id": "worker"})
    assert isinstance(found, placement.Wait)
    assert "master" in found.reason


@pytest.mark.feature("seat-priority-hive-order")
def test_a_pending_logical_seat_wait_survives_release_of_one_failed_attempt() -> None:
    from scripts import seat_priority as p

    redis = StoreDouble()
    request = p.Request("fixture/old-attempt", "expert", owner="fixture/lineage")
    p.remember(redis, "hive:remote", request, "full")
    admission.release(redis, "remote", request.member)
    retry = p.Request("fixture/new-attempt", "expert", owner="fixture/lineage")
    assert p.check(redis, retry, p.Room("hive:remote", 2, 0)).allowed
    assert not p.check(redis, p.Request("fixture/worker", "eng"), p.Room("hive:remote", 2, 0)).allowed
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
def test_a_master_reservation_obeys_the_operator_hive_cap(setup: SimpleNamespace) -> None:
    from tests.hive.test_controller_launch import write_hive

    write_hive(setup, max_agents=0)
    selected = SimpleNamespace(hive="remote", master_placement=object(), first=False)
    master = SimpleNamespace(name="master", lane="master", task={"id": "master"})
    assert setup.launcher.reserve_room(master, selected)
    assert admission.pending(setup.store.redis, "remote") == 0
