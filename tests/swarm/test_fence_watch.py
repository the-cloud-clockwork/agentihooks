"""A transaction that watches a swarm's fencing state aborts on that swarm's own fence revision, without the stamp every
batch leaves in the hash all swarms share."""

from typing import Any

import pytest

from scripts.events.redis_state import RedisStateStore
from scripts.swarm import fencing
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from scripts.tick.adapters.records_redis import RedisRecords
from scripts.tick.ports.records import BLIND, FencedBatch, RecordWrite

pytestmark = pytest.mark.unit


@pytest.fixture
def store() -> RedisStore:
    import fakeredis

    saved = RedisStore(fakeredis.FakeRedis(decode_responses=True))
    for slug in ("sw", "other"):
        saved.create(SwarmConfig(slug, "/repo", 1, 0))
        fencing.migrate_records(saved, slug, writers_upgraded=True)
    return saved


def unstamped_batch(store: RedisStore, slug: str) -> None:
    shared = RedisStateStore(store.redis, fencing.BUCKET).watch_key
    before = store.redis.hgetall(shared)
    RedisRecords(store.redis).fenced_batch(slug, FencedBatch((RecordWrite("put", "fences", "f", BLIND, 1),)))
    assert store.redis.hgetall(shared) == before


@pytest.mark.feature("fence-watch-per-swarm")
@pytest.mark.parametrize("slug, aborts", [("sw", True), ("other", False)])
def test_a_transaction_fails_only_when_its_own_swarms_fence_revision_moves(
    store: RedisStore, slug: str, aborts: bool
) -> None:
    from redis.exceptions import WatchError

    with store.redis.pipeline() as pipe:
        fencing.watch(store, "sw", pipe)
        unstamped_batch(store, slug)
        pipe.multi()
        pipe.set("written", 1)
        if aborts:
            with pytest.raises(WatchError):
                pipe.execute()
        else:
            pipe.execute()
    assert store.redis.exists("written") == (0 if aborts else 1)


@pytest.mark.feature("fence-watch-per-swarm")
def test_a_write_of_one_swarm_leaves_the_hash_all_swarms_share_alone(store: RedisStore) -> None:
    shared = RedisStateStore(store.redis, fencing.BUCKET).watch_key
    before = store.redis.hgetall(shared)
    fencing.write(store, "sw", lambda doc: doc.update(epoch=3))
    assert fencing.read(store, "sw")["epoch"] == 3
    assert store.redis.hgetall(shared) == before


@pytest.mark.feature("fence-watch-per-swarm")
@pytest.mark.parametrize("slug, claimed", [("sw", False), ("other", True)])
def test_a_claim_is_refused_when_its_swarms_fence_moves_meanwhile(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch, slug: str, claimed: bool
) -> None:
    agent = AgentRecord("sw-eng-1", "eng", "t1", seat="eng-1@sw", state="working")
    store.put_agent("sw", agent)

    def moved(*_: Any) -> bool:
        unstamped_batch(store, slug)
        return False

    monkeypatch.setattr(store, "authority_held", moved)
    assert store.ensure_claim("sw", agent, 60_000) is claimed
    assert store.redis.get(store.key("sw", "claim", "t1")) == (agent.name if claimed else None)


@pytest.mark.feature("fence-watch-per-swarm")
@pytest.mark.parametrize("slug, tries", [("sw", 2), ("other", 1)])
def test_a_retirement_looks_again_when_its_swarms_fence_moves_meanwhile(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch, slug: str, tries: int
) -> None:
    store.put_agent("sw", AgentRecord("sw-eng-1", "eng", "t1", seat="eng-1@sw", state="working"))
    looks: list[str] = []

    def kept(*_: Any) -> bool:
        looks.append(slug)
        if len(looks) == 1:
            unstamped_batch(store, slug)
        return True

    monkeypatch.setattr(store, "_occupants_kept", kept)
    assert store.drop_agent("sw", "sw-eng-1")
    assert len(looks) == tries
    assert store.agents("sw") == []
