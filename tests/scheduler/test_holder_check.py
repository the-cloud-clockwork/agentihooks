"""The fresh session check that the live scheduler lease of a swarm's seat crons names its machine and seat."""

import json
import time
from typing import Any

import pytest

from scripts.feature_checks import scheduler_holder
from scripts.scheduler.lease import Holder, acquire, release
from scripts.swarm import fresh_proof, seat_crons
from scripts.swarm import store as stores
from scripts.swarm.store import RedisStore
from tests.store_double import StoreDouble

CHECK = "scheduler-names-holder"
SEAT = "master@probe"
HOUR_S = 3600


def dispatched(store: RedisStore, slug: str, holder: Holder, ended: bool = True) -> None:
    """Hold the lease of a swarm's seat cron document for this holder, and let it go when the dispatch ended."""
    on = seat_crons.document(store, slug)
    held = acquire(on.state, on.name("entries"), holder=holder)
    if ended:
        release(on.state, held)


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> RedisStore:
    found = RedisStore(StoreDouble())
    for slug in ("probe", "quiet"):
        found.redis.sadd(f"{stores.PREFIX}:index", slug)
    monkeypatch.setattr(stores, "redis_client", lambda environ=None: found.redis)
    return found


def rewrite(store: RedisStore, change: Any) -> None:
    on = seat_crons.document(store, "probe")
    entry = on.state.get(on.name("entries"))
    assert entry is not None and entry.value
    document = json.loads(entry.value)
    change(document)
    on.state.update(on.name("entries"), json.dumps(document).encode(), entry.revision)


@pytest.mark.feature("scheduler-lease-names-its-holder")
@pytest.mark.parametrize("ended", [True, False])
def test_the_check_passes_on_a_lease_that_names_its_machine_and_front_door_seat(store: RedisStore, ended: bool) -> None:
    assert fresh_proof.CHECKS[CHECK] is scheduler_holder.named
    assert fresh_proof.CHECKS[CHECK]() is False
    dispatched(store, "probe", Holder("vm", SEAT), ended)
    assert fresh_proof.CHECKS[CHECK]() is True


@pytest.mark.feature("scheduler-lease-names-its-holder")
@pytest.mark.parametrize("holder", [Holder("vm"), Holder("vm", "master@quiet"), Holder("", SEAT)])
def test_the_check_fails_on_a_lease_with_no_machine_or_another_seat(store: RedisStore, holder: Holder) -> None:
    dispatched(store, "quiet", Holder("vm", "master@quiet"))
    dispatched(store, "probe", holder)
    assert fresh_proof.CHECKS[CHECK]() is False


@pytest.mark.feature("scheduler-lease-names-its-holder")
def test_the_check_fails_on_a_lease_written_by_a_scheduler_that_names_nobody(store: RedisStore) -> None:
    dispatched(store, "probe", Holder("vm", SEAT), ended=False)
    rewrite(store, lambda document: [document["lease"].pop(name) for name in ("machine", "seat")])
    assert fresh_proof.CHECKS[CHECK]() is False


@pytest.mark.feature("scheduler-lease-names-its-holder")
def test_the_check_judges_no_lease_that_ended_hours_ago(store: RedisStore) -> None:
    dispatched(store, "probe", Holder("vm", SEAT))
    rewrite(store, lambda document: document["last_lease"].update(at=time.time() - 3 * HOUR_S))
    assert fresh_proof.CHECKS[CHECK]() is False
    dispatched(store, "quiet", Holder("vm", "master@quiet"))
    assert fresh_proof.CHECKS[CHECK]() is True
