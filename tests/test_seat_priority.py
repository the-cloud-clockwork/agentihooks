from typing import Any

import pytest

from tests.store_double import StoreDouble


@pytest.fixture
def redis() -> StoreDouble:
    return StoreDouble()


@pytest.mark.feature("seat-priority-one-order")
@pytest.mark.parametrize("resource", ["hive:workstation", "account:claude:a", "launch:claude:a"])
def test_waiting_priority_holds_every_resource_including_worker_successors(redis: Any, resource: str) -> None:
    from scripts.seat_priority import Request, Resource, decide

    expert = Request("proof", "expert-seat", "expert")
    assert not decide(redis, expert, Resource(resource, 1, 1), now_ms=1000).allowed
    worker = Request("proof", "worker-next", "eng", predecessor="worker-old")
    refused = decide(redis, worker, Resource(resource, 0, 1), now_ms=2000)
    assert not refused.allowed and "expert" in refused.reason
    master = Request("proof", "master-seat", "master")
    assert decide(redis, master, Resource(resource, 0, 1), now_ms=2000).allowed
    assert decide(redis, worker, Resource(f"{resource}:other", 0, 1), now_ms=2000).allowed


@pytest.mark.feature("seat-priority-one-order")
@pytest.mark.parametrize("resource", ["hive:workstation", "account:claude:a", "launch:claude:a"])
def test_full_resource_asks_lowest_class_longest_idle_with_verified_pushed_work(redis: Any, resource: str) -> None:
    from scripts.seat_priority import Candidate, Request, Resource, decide

    candidates = (
        Candidate("expert", "expert", "idle", 1, True),
        Candidate("slave", "slave", "waiting", 1, True),
        Candidate("newer", "eng", "waiting", 20, True),
        Candidate("oldest", "ci", "idle", 10, True),
        Candidate("unpushed", "eng", "idle", 0, False),
        Candidate("unknown", "eng", "idle", 0, None),
        Candidate("busy", "eng", "working", 0, True),
    )
    result = decide(
        redis, Request("proof", "priority", "master"), Resource(resource, 1, 1), now_ms=1000, candidates=candidates
    )
    assert not result.allowed and result.handover is not None
    assert result.handover.name == "oldest"
    assert (
        decide(
            redis, Request("proof", "priority", "master"), Resource(resource, 1, 1), now_ms=1001, candidates=candidates
        ).handover
        is None
    )


@pytest.mark.feature("seat-priority-one-order")
@pytest.mark.parametrize("lane", ["master", "expert", "slave", "eng"])
@pytest.mark.parametrize("resource", ["hive:workstation", "account:claude:a", "launch:claude:a"])
def test_launch_credits_itself_but_never_exceeds_a_hard_cap(redis: Any, resource: str, lane: str) -> None:
    from scripts.seat_priority import Request, Resource, decide

    request = Request("proof", "self", lane)
    assert decide(redis, request, Resource(resource, 1, 1, own=1), now_ms=1000).allowed
    assert not decide(redis, request, Resource(resource, 2, 1, own=1), now_ms=1000).allowed
    assert not decide(redis, request, Resource(resource, 1, 0, own=1), now_ms=1000).allowed


@pytest.mark.feature("seat-priority-one-order")
@pytest.mark.parametrize("resource", ["hive:workstation", "account:claude:a", "launch:claude:a"])
def test_finished_request_releases_its_priority_hold_immediately(redis: Any, resource: str) -> None:
    from scripts.seat_priority import Request, Resource, clear, decide

    expert = Request("proof", "expert-seat", "expert")
    assert not decide(redis, expert, Resource(resource, 1, 1), now_ms=1000).allowed
    clear(redis, expert)
    assert decide(redis, Request("proof", "worker", "eng"), Resource(resource, 0, 1), now_ms=1001).allowed


@pytest.mark.feature("seat-priority-one-order")
@pytest.mark.parametrize("resource", ["hive:workstation", "account:claude:a", "launch:claude:a"])
def test_named_hive_affinity_has_no_other_offer(redis: Any, resource: str) -> None:
    from scripts.seat_priority import Request, Resource, decide

    wrong = Request("proof", "expert-seat", "expert", hive="other", required_hive="workstation")
    assert not decide(redis, wrong, Resource(resource, 0, 30), now_ms=1000).allowed
    right = Request("proof", "expert-seat", "expert", hive="workstation", required_hive="workstation")
    assert decide(redis, right, Resource(resource, 0, 30), now_ms=1001).allowed


@pytest.mark.feature("seat-priority-one-order")
@pytest.mark.parametrize("lane", ["master", "expert"])
@pytest.mark.parametrize("resource", ["hive:workstation", "account:claude:a", "launch:claude:a"])
def test_two_minute_empty_seat_has_one_item_with_the_current_refusal(redis: Any, resource: str, lane: str) -> None:
    from scripts.seat_priority import Request, Resource, decide

    request = Request("proof", "empty-seat", lane)
    assert not decide(redis, request, Resource(resource, 1, 1), now_ms=1000).overdue
    assert not decide(redis, request, Resource(resource, 1, 1), now_ms=120999).overdue
    alarm = decide(redis, request, Resource(resource, 2, 2), now_ms=121000)
    assert alarm.overdue and "2 of 2" in alarm.reason
    assert not decide(redis, request, Resource(resource, 2, 2), now_ms=121001).overdue


@pytest.mark.feature("seat-priority-one-order")
def test_profile_derives_the_same_order_without_a_priority_setting(redis: Any) -> None:
    from scripts.seat_priority import Request, Resource, decide

    expert = Request("proof", "helper", "eng", profile="anton,expert,brain")
    assert not decide(redis, expert, Resource("hive:root", 1, 1), now_ms=1000).allowed
    assert not decide(redis, Request("proof", "slave", "slave"), Resource("hive:root", 0, 1), now_ms=1001).allowed
    assert decide(redis, Request("proof", "master", "master"), Resource("hive:root", 0, 1), now_ms=1001).allowed
