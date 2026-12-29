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
def test_recording_or_releasing_the_launch_removes_its_priority_wait() -> None:
    from scripts import seat_priority as p

    redis = StoreDouble()
    request = p.Request("fixture/expert", "expert")
    for complete in (admission.record, admission.release):
        p.remember(redis, "hive:remote", request, "full")
        complete(redis, "remote", request.member)
        assert p.check(redis, p.Request("fixture/worker", "eng"), p.Room("hive:remote", 2, 0)).allowed
