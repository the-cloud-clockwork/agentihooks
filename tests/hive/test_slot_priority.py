from dataclasses import replace
from types import SimpleNamespace

import pytest

from scripts import launch_admission, seat_priority
from scripts.hive import admission
from scripts.swarm import local_slots
from tests.hive.test_controller_launch import setup as setup


@pytest.mark.parametrize("higher", ["master", "expert"])
@pytest.mark.feature("seat-priority-slot-order")
def test_a_local_claim_cannot_take_a_waiting_higher_class_slot(
    setup: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, higher: str
) -> None:
    monkeypatch.setattr(local_slots, "live", lambda: set())
    slug = setup.config.slug
    seat_priority.remember(setup.store.redis, "slots:host", seat_priority.Request("first", higher), "no slot")
    request = seat_priority.Request(f"{slug}/next", "eng", owner=f"{slug}/task")

    assert local_slots.claim(setup.store, "host", slug, "task", request, 1) == 1
    assert setup.store.redis.hgetall(local_slots.key("host")) == {}


@pytest.mark.feature("seat-priority-slot-order")
def test_a_local_claim_uses_its_actual_profile_and_keeps_its_own_credit(
    setup: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(local_slots, "live", lambda: set())
    slug = setup.config.slug
    seat_priority.remember(setup.store.redis, "slots:host", seat_priority.Request("worker", "eng"), "no slot")
    request = seat_priority.Request(f"{slug}/next", "review", "expert", owner=f"{slug}/task")

    assert local_slots.claim(setup.store, "host", slug, "task", request, 1) == 0
    assert local_slots.claim(setup.store, "host", slug, "task", request, 1) == 0
    assert set(setup.store.redis.hgetall(local_slots.key("host"))) == {request.member}


@pytest.mark.feature("seat-priority-slot-order")
def test_a_wait_on_another_host_does_not_consume_a_local_slot(
    setup: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(local_slots, "live", lambda: set())
    slug = setup.config.slug
    seat_priority.remember(setup.store.redis, "slots:other", seat_priority.Request("first", "expert"), "no slot")
    assert local_slots.claim(setup.store, "host", slug, "task", "next", 1) == 0
    assert set(setup.store.redis.hgetall(local_slots.key("host"))) == {f"{slug}/next"}


@pytest.mark.parametrize("dry_run", [False, True])
@pytest.mark.feature("seat-priority-slot-order")
def test_a_worker_successor_cannot_take_a_waiting_expert_slot_or_change_receipts(
    setup: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, dry_run: bool
) -> None:
    monkeypatch.setattr(local_slots, "live", lambda: set())
    slug = setup.config.slug
    seat_priority.remember(setup.store.redis, "slots:host", seat_priority.Request("first", "expert"), "no slot")
    identity = seat_priority.Request(f"{slug}/next", "eng", owner=f"{slug}/task")
    request = local_slots.Successor("host", slug, "next", 1, priority=identity)
    before = setup.store.redis.hgetall(seat_priority.key("slots:host"))

    assert local_slots.claim_successor(setup.store, request, dry_run=dry_run) == 1
    assert request.receipts == {}
    assert setup.store.redis.hgetall(local_slots.key("host")) == {}
    if dry_run:
        assert setup.store.redis.hgetall(seat_priority.key("slots:host")) == before


@pytest.mark.feature("seat-priority-slot-order")
def test_a_successor_keeps_its_predecessor_when_a_higher_class_waits(setup: SimpleNamespace) -> None:
    assert admission.reserve(setup.store.redis, "host", "old", 1)[0]
    previous = setup.store.redis.zscore(admission.key("host"), "old")
    seat_priority.remember(setup.store.redis, "hive:host", seat_priority.Request("first", "expert"), "no place")
    request = seat_priority.Request("next", "eng")

    assert admission.reserve_successor(setup.store.redis, "host", request, 1, "old") is None
    assert setup.store.redis.zscore(admission.key("host"), "old") == previous
    assert admission.pending(setup.store.redis, "host") == 1


@pytest.mark.feature("seat-priority-slot-order")
def test_retrying_a_successor_reservation_never_counts_its_own_place(setup: SimpleNamespace) -> None:
    first = admission.reserve_successor(setup.store.redis, "host", "next", 1)
    assert first is not None
    retried = admission.reserve_successor(setup.store.redis, "host", "next", 1)
    assert retried is not None
    admission.restore(setup.store.redis, retried)
    assert setup.store.redis.zscore(admission.key("host"), "next") == first.expires


@pytest.mark.feature("seat-priority-slot-order")
def test_a_successor_reservation_preserves_named_hive_affinity(setup: SimpleNamespace) -> None:
    request = seat_priority.Request("next", "expert", hive="home")
    assert admission.reserve_successor(setup.store.redis, "other", request, 1) is None
    assert admission.pending(setup.store.redis, "other") == 0
    assert setup.store.redis.hgetall(seat_priority.key("hive:other")) == {}


@pytest.mark.feature("seat-priority-slot-order")
def test_successful_native_completion_clears_only_its_logical_priority_waits(setup: SimpleNamespace) -> None:
    slug = setup.config.slug
    identity = seat_priority.Request(f"{slug}/next", "expert", owner=f"{slug}/task")
    request = local_slots.Successor("host", slug, "next", 1, priority=identity)
    other = replace(identity, member="other", owner="other")
    for resource in ("slots:host", "hive:host"):
        seat_priority.remember(setup.store.redis, resource, identity, "no place")
        seat_priority.remember(setup.store.redis, resource, other, "no place")
    launch_admission.CURRENT.set((setup.store, request))

    launch_admission.finish(True)

    for resource in ("slots:host", "hive:host"):
        assert set(setup.store.redis.hgetall(seat_priority.key(resource))) == {"other"}
