import asyncio
import os
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

import nats.errors as nats_errors
import pytest

from scripts.events import config, factory, nats, nats_payload, scheduler_state, state
from scripts.events.bus import PayloadTooLarge, StateConflict, StateRefused
from scripts.events.config import BusConfig
from scripts.events.redis_state import RedisStateStore

pytestmark = pytest.mark.unit

SCOPED_BOUND = {
    config.BACKEND_ENV: "nats",
    config.URL_ENV: "nats://bus.example.test:4222",
    config.SCOPED_ENV: "1",
    config.BIND_ENV: "1",
    state.BUS_BUCKETS_ENV: "routing",
}


@dataclass
class _Bus:
    opened: list[tuple[str, bool]] = field(default_factory=list)

    def state(self, bucket: str, fleet: bool = False) -> str:
        self.opened.append((bucket, fleet))
        return f"store:{bucket}"

    def close(self) -> None:
        return None


@pytest.fixture
def buses(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[tuple[BusConfig, _Bus]]]:
    opened: list[tuple[BusConfig, _Bus]] = []

    def open_bus(found: BusConfig) -> _Bus:
        bus = _Bus()
        opened.append((found, bus))
        return bus

    state._root.cache_clear()
    monkeypatch.setattr(factory, "open_bus", open_bus)
    yield opened
    state._root.cache_clear()


@pytest.mark.feature("fleet-state-buckets-root-kv")
def test_a_listed_bucket_is_on_the_bus_while_the_global_backend_stays_redis() -> None:
    environ = {state.BUS_BUCKETS_ENV: "routing, names"}

    assert state.backend(environ, "routing") == "bus"
    assert state.backend(environ, "names") == "bus"
    assert state.backend(environ, "operator-words") == "redis"
    assert state.backend(environ) == "redis"


@pytest.mark.feature("fleet-state-buckets-root-kv")
@pytest.mark.parametrize("pinned", ["fencing", "counters"])
def test_listing_fencing_or_counters_is_refused(pinned: str) -> None:
    environ = {state.BUS_BUCKETS_ENV: f"routing,{pinned}"}

    with pytest.raises(ValueError, match=f"cannot list {pinned}; those buckets stay on Redis"):
        state.backend(environ, "routing")
    with pytest.raises(ValueError, match=f"cannot list {pinned}"):
        state.open_state("routing", environ)


@pytest.mark.feature("fleet-state-buckets-root-kv")
def test_a_listed_bucket_opens_unscoped_root_kv_under_a_scoped_bound_bus(buses: list) -> None:
    assert state.open_state("routing", SCOPED_BOUND) == "store:routing"

    [(opened, bus)] = buses
    assert (opened.backend, opened.scoped, opened.provision) == ("nats", False, False)
    assert bus.opened == [("routing", True)]


@pytest.mark.feature("fleet-state-buckets-root-kv")
def test_the_unscoped_root_bus_is_opened_once_per_config(buses: list) -> None:
    state.open_state("routing", SCOPED_BOUND)
    state.open_state("names", {**SCOPED_BOUND, state.BUS_BUCKETS_ENV: "routing,names"})
    state.open_state("routing", SCOPED_BOUND)

    assert len(buses) == 1
    assert buses[0][1].opened == [("routing", True), ("names", True), ("routing", True)]


@pytest.mark.feature("fleet-state-buckets-root-kv")
def test_for_store_keeps_an_unlisted_bucket_on_the_redis_store(buses: list) -> None:
    import fakeredis

    from scripts.swarm.store import RedisStore

    store = RedisStore(fakeredis.FakeRedis(decode_responses=True))
    kept = state.for_store(store, "metrics-interval", SCOPED_BOUND)

    assert isinstance(kept, RedisStateStore)
    assert kept.redis is store.redis
    assert state.for_store(store, "routing", SCOPED_BOUND) == "store:routing"


@pytest.mark.feature("fleet-state-buckets-root-kv")
def test_an_empty_list_keeps_every_error_tuple_unchanged() -> None:
    import redis.exceptions as redis_errors

    for environ in ({}, {state.BUS_BUCKETS_ENV: ""}, {state.BUS_BUCKETS_ENV: " , "}):
        assert state.unavailable(environ) == (redis_errors.RedisError, OSError, StateConflict)
        assert state.unanswered(environ) == (redis_errors.ConnectionError, redis_errors.TimeoutError, OSError)
        assert state.refused(environ) == (
            redis_errors.AuthenticationError,
            redis_errors.AuthenticationWrongNumberOfArgsError,
            redis_errors.NoPermissionError,
        )
    assert state.unavailable({state.BACKEND_ENV: "bus"}) == (nats_errors.Error, OSError, RuntimeError, StateConflict)


@pytest.mark.feature("fleet-state-buckets-root-kv")
def test_a_non_empty_list_widens_the_error_tuples_to_both_backends() -> None:
    import redis.exceptions as redis_errors

    environ = {state.BUS_BUCKETS_ENV: "routing"}

    assert {redis_errors.RedisError, nats_errors.Error, RuntimeError} <= set(state.unavailable(environ))
    assert {redis_errors.TimeoutError, nats_errors.TimeoutError} <= set(state.unanswered(environ))
    assert {redis_errors.NoPermissionError, StateRefused} <= set(state.refused(environ))
    assert StateRefused not in state.unavailable(environ)
    assert not issubclass(StateRefused, state.unavailable(environ))


@pytest.mark.feature("fleet-state-buckets-root-kv")
def test_the_scheduler_backend_ignores_the_bucket_list() -> None:
    assert scheduler_state.backend({state.BUS_BUCKETS_ENV: "routing,names,hives"}) == "redis"


@pytest.mark.feature("fleet-state-buckets-root-kv")
def test_the_fleet_bucket_names_are_the_ones_each_family_opens() -> None:
    from hooks.context import operator_words
    from scripts.hive import hive_state
    from scripts.routing import settings
    from scripts.swarm import metrics, metrics_fleet, name_state

    assert state.FLEET_BUCKETS == (
        metrics.BUCKET,
        metrics_fleet.CHECKPOINTS,
        settings.BUCKET,
        name_state.BUCKET,
        operator_words.BUCKET,
        hive_state.RECORDS,
        hive_state.CREDENTIALS,
    )


@pytest.mark.feature("fleet-state-buckets-root-kv")
def test_a_store_without_pages_refuses_an_oversize_value_without_writing_one() -> None:
    written: list[str] = []

    async def write(key: str, value: bytes) -> None:
        written.append(key)

    with pytest.raises(PayloadTooLarge, match="this store writes no pages"):
        asyncio.run(nats_payload.encode(write, os.urandom(4096), 1024, "scope", chunked=False))
    assert written == []


async def _noted(refusals: nats.Refusals, text: str) -> None:
    async def then(error: Exception) -> None:
        return None

    await refusals.recording(then)(Exception(text))


class _Loop:
    """A bus loop whose call reports the given server error while it waits, then times out."""

    def __init__(self, refusals: nats.Refusals, reported: str | None) -> None:
        self.refusals = refusals
        self.reported = reported

    def run(self, coro: Any) -> Any:
        coro.close()
        if self.reported is not None:
            asyncio.run(_noted(self.refusals, self.reported))
        raise nats_errors.TimeoutError


def _store(reported: str | None) -> tuple[nats.NatsStateStore, nats.Refusals]:
    refusals = nats.Refusals()
    store = object.__new__(nats.NatsStateStore)
    store._loop = _Loop(refusals, reported)  # pyright: ignore[reportAttributeAccessIssue]
    store._bucket = "routing"
    store._refusals = refusals
    return store, refusals


async def _pending() -> None:
    return None


@pytest.mark.feature("fleet-state-buckets-root-kv")
def test_a_timeout_after_a_violation_on_the_bucket_is_a_refusal() -> None:
    store, _ = _store('nats: Permissions Violation for Publish to "$KV.routing.cap"')

    with pytest.raises(StateRefused, match=r'publish to "\$kv\.routing\.cap"'):
        store._run(_pending())


@pytest.mark.feature("fleet-state-buckets-root-kv")
@pytest.mark.parametrize(
    "violation",
    [None, 'nats: permissions violation for publish to "$kv.routing-other.cap"', "nats: slow consumer"],
)
def test_a_timeout_without_a_violation_on_the_bucket_stays_a_timeout(violation: str | None) -> None:
    store, _ = _store(violation)

    with pytest.raises(nats_errors.TimeoutError):
        store._run(_pending())


@pytest.mark.feature("fleet-state-buckets-root-kv")
def test_a_violation_reported_before_the_call_is_not_its_refusal() -> None:
    store, refusals = _store(None)
    asyncio.run(_noted(refusals, 'nats: permissions violation for publish to "$kv.routing.cap"'))

    with pytest.raises(nats_errors.TimeoutError):
        store._run(_pending())


@pytest.mark.feature("fleet-state-buckets-root-kv")
def test_a_credential_without_the_purge_grant_writes_no_pages() -> None:
    from scripts.events import nkey
    from scripts.hive import nats_grant

    account, user = nkey.create(nkey.ACCOUNT), nkey.create(nkey.USER)

    def signed(claims: dict) -> str:
        return nkey.creds(nkey.encode_jwt(account, user.public, "u", claims), user.seed)

    member = signed(nats_grant.member_claims(user.public, ("rig",), member="m1"))
    endpoint = signed(nats_grant.hive_join_claims(user.public))

    assert not nats.purges(member, "hives")
    assert nats.purges(endpoint, "hives")
    assert nats.purges(endpoint, "hive-credentials")
    assert nats.purges(None, "hives")
