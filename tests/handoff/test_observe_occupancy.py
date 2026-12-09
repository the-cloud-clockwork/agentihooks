import json
from typing import Any

import fakeredis
import pytest

from scripts.handoff import transfers
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig

pytestmark = pytest.mark.unit


@pytest.fixture
def store() -> RedisStore:
    result = RedisStore(fakeredis.FakeRedis(decode_responses=True))
    result.create(SwarmConfig("sw", "/repo", 1, 0))
    return result


def put_transfer(
    store: RedisStore,
    name: str,
    seat: str,
    generation: int,
    successor: str = "successor",
    binding: str = "pending",
) -> dict[str, Any]:
    row = {
        "id": name,
        "at": 1,
        "seat": seat,
        "successor": successor,
        "generation": generation,
        "binding": {"state": binding},
        "continuity": {"state": "pending"},
    }
    store.redis.hset(store.key("sw", "transfers"), name, json.dumps(row))
    return row


@pytest.mark.parametrize("generation", [-1, 0, 1, 2, 3])
@pytest.mark.parametrize("occupant", ["successor", "different"])
@pytest.mark.feature("handoff-observe-occupants")
def test_observe_requires_the_current_occupant_and_exact_generation(
    store: RedisStore, generation: int, occupant: str
) -> None:
    seat = "eng-1@sw"
    store.seats.occupy(seat, "successor", 1)
    store.seats.occupy(seat, occupant, 2)
    row = put_transfer(store, "transfer", seat, generation)
    transfers.observe(store, "sw", {"successor"})
    result = transfers.get(store, "sw", row["id"])
    if generation == 2 and occupant == "successor":
        assert result["binding"]["state"] == "live"
        assert result["binding"]["session"] == "successor"
        assert result["continuity"] == row["continuity"]
    else:
        assert result == row


@pytest.mark.feature("handoff-observe-occupants")
def test_observe_keeps_a_transfer_for_a_missing_seat_unchanged(store: RedisStore) -> None:
    row = put_transfer(store, "transfer", "eng-1@sw", 0)
    transfers.observe(store, "sw", {"successor"})
    assert transfers.get(store, "sw", row["id"]) == row


@pytest.mark.parametrize("state", ["starting", "launching"])
@pytest.mark.feature("handoff-observe-occupants")
def test_observe_keeps_an_unlaunched_successor_pending(store: RedisStore, state: str) -> None:
    seat = "eng-1@sw"
    store.seats.occupy(seat, "successor", 1)
    store.put_agent("sw", AgentRecord("successor", "eng", "task", seat=seat, state=state))
    row = put_transfer(store, "transfer", seat, 1)
    transfers.observe(store, "sw", {"successor"})
    assert transfers.get(store, "sw", row["id"]) == row


@pytest.mark.feature("handoff-observe-occupants")
def test_observe_preserves_a_live_binding_after_the_occupant_changes(store: RedisStore) -> None:
    seat = "eng-1@sw"
    row = put_transfer(store, "transfer", seat, 1, binding="live")
    store.seats.occupy(seat, "different", 1)
    transfers.observe(store, "sw", set())
    assert transfers.get(store, "sw", row["id"]) == row
