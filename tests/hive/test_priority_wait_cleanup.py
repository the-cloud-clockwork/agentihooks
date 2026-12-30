import json
from collections.abc import Callable
from dataclasses import asdict, replace
from types import SimpleNamespace
from typing import Any

import pytest

from scripts import launch_admission
from scripts import seat_priority as p
from scripts.swarm import expert_lineage, local_slots
from scripts.swarm.store import RedisStore, SwarmError
from tests.hive.test_controller_launch import live_order
from tests.hive.test_controller_launch import setup as setup
from tests.swarm.expert_fixture import started

RESOURCES = ("hive:host", "slots:host", "account:claude:chosen")


def waiting(store: RedisStore, request: p.Request) -> None:
    for resource in RESOURCES:
        p.remember(store.redis, resource, request, "no place")


@pytest.mark.feature("seat-priority-wait-cleanup")
def test_cancelling_one_intent_frees_every_resource_and_preserves_other_waiters(setup: SimpleNamespace) -> None:
    request = p.Request("next", "expert", owner="intent")
    other = replace(request, member="other", owner="other")
    waiting(setup.store, request)
    waiting(setup.store, other)

    p.forget_owner(setup.store.redis, request.identity)

    for resource in RESOURCES:
        assert set(setup.store.redis.hgetall(p.key(resource))) == {other.identity}


@pytest.mark.feature("seat-priority-wait-cleanup")
def test_an_old_member_cannot_clear_the_successor_of_its_logical_intent(setup: SimpleNamespace) -> None:
    old = p.Request("old", "expert", owner="intent")
    waiting(setup.store, old)
    waiting(setup.store, replace(old, member="next"))

    p.forget_owner(setup.store.redis, old.identity, member=old.member)

    for resource in RESOURCES:
        assert not p.check(setup.store.redis, p.Request("worker", "eng"), p.Room(resource, 1, 0)).allowed


@pytest.mark.feature("seat-priority-wait-cleanup")
def test_releasing_one_resource_preserves_the_intents_other_waits(setup: SimpleNamespace) -> None:
    request = p.Request("next", "expert", owner="intent")
    waiting(setup.store, request)
    p.forget(setup.store.redis, RESOURCES[0], request.identity)

    p.forget_owner(setup.store.redis, request.identity)

    for resource in RESOURCES:
        assert setup.store.redis.hgetall(p.key(resource)) == {}


@pytest.mark.feature("seat-priority-wait-cleanup")
@pytest.mark.parametrize("success", [False, True])
def test_native_completion_clears_all_resources_only_after_success(setup: SimpleNamespace, success: bool) -> None:
    identity = p.Request(f"{setup.config.slug}/next", "expert", owner="intent")
    request = local_slots.Successor("host", setup.config.slug, "next", 1, priority=identity)
    waiting(setup.store, identity)
    launch_admission.CURRENT.set((setup.store, request))

    launch_admission.finish(success)

    for resource in RESOURCES:
        assert bool(setup.store.redis.hgetall(p.key(resource))) is not success


@pytest.mark.feature("seat-priority-wait-cleanup")
def test_verified_hive_seating_clears_the_intents_account_wait_too(setup: SimpleNamespace) -> None:
    _, order, ack = live_order(setup, "subscription")
    request = p.Request(f"fixture/{order.execution_id}", "expert", owner=f"fixture/{order.task}")
    p.remember(setup.store.redis, "account:claude:chosen", request, "no account")

    setup.launcher.complete(order, ack)

    assert setup.store.redis.hgetall(p.key("account:claude:chosen")) == {}


@pytest.mark.feature("seat-priority-wait-cleanup")
@pytest.mark.parametrize("kind", ["native", "hive"])
def test_successful_seating_still_clears_waits_written_before_the_owner_index(
    setup: SimpleNamespace, kind: str
) -> None:
    order = ack = None
    if kind == "hive":
        _, order, ack = live_order(setup, "subscription")
        identity = p.Request(f"fixture/{order.execution_id}", "expert", owner=f"fixture/{order.task}")
        machine = order.hive
    else:
        identity = p.Request("next", "expert", owner="intent")
        machine = "host"
        request = local_slots.Successor(machine, setup.config.slug, "next", 1, priority=identity)
        launch_admission.CURRENT.set((setup.store, request))
    resources = (f"hive:{machine}", f"slots:{machine}")
    for resource in resources:
        setup.store.redis.hset(p.key(resource), identity.identity, json.dumps(asdict(p.Wait(identity, 1, "no place"))))

    if order is not None and ack is not None:
        setup.launcher.complete(order, ack)
    else:
        launch_admission.finish(True)

    for resource in resources:
        assert setup.store.redis.hgetall(p.key(resource)) == {}


@pytest.mark.feature("seat-priority-wait-cleanup")
def test_stopping_an_expert_lineage_releases_all_its_waiting_resources(setup: SimpleNamespace) -> None:
    lineage = started(setup.store)
    request = p.Request("sw/next", "expert", owner=f"sw/{lineage.id}")
    waiting(setup.store, request)

    expert_lineage.stop(setup.store, "sw", lineage.id, lineage.started_by, "the work ended", 2_000)

    for resource in RESOURCES:
        assert setup.store.redis.hgetall(p.key(resource)) == {}


@pytest.mark.feature("seat-priority-wait-cleanup")
def test_a_refused_lineage_end_preserves_the_waiting_intent(setup: SimpleNamespace) -> None:
    request = p.Request("sw/next", "expert", owner="sw/missing")
    waiting(setup.store, request)

    with pytest.raises(SwarmError, match="no expert lineage"):
        expert_lineage.stop(setup.store, "sw", "missing", "operator", "the work ended", 2_000)

    for resource in RESOURCES:
        assert setup.store.redis.hgetall(p.key(resource))


@pytest.mark.feature("seat-priority-wait-cleanup")
def test_cleanup_retries_when_the_same_intent_starts_waiting_for_another_resource(
    setup: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    request = p.Request("next", "expert", owner="intent")
    p.remember(setup.store.redis, RESOURCES[0], request, "no place")
    original = p.step
    arrived = False

    def race(redis: Any, body: Callable[[Any], Any], keys: tuple[str, ...]) -> Any:
        nonlocal arrived
        if not arrived:
            arrived = True
            p.remember(redis, RESOURCES[1], request, "no slot")
        return original(redis, body, keys)

    monkeypatch.setattr(p, "step", race)

    p.forget_owner(setup.store.redis, request.identity)

    for resource in RESOURCES[:2]:
        assert setup.store.redis.hgetall(p.key(resource)) == {}
