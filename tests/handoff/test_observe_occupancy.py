import json
from typing import Any
from unittest.mock import patch

import pytest

from scripts.handoff import transfers
from scripts.inbox.seats import PREFIX
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig

pytestmark = pytest.mark.unit


@pytest.fixture
def store() -> RedisStore:
    import fakeredis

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


def observe_commands(store: RedisStore, live: set[str]) -> tuple[list[tuple[Any, ...]], list[list[tuple[Any, ...]]]]:
    direct: list[tuple[Any, ...]] = []
    batches: list[list[tuple[Any, ...]]] = []
    original_command = store.redis.execute_command
    original_pipeline = store.redis.pipeline

    def command(*args: Any, **kwargs: Any) -> Any:
        direct.append(args)
        return original_command(*args, **kwargs)

    def pipeline(*args: Any, **kwargs: Any) -> Any:
        pipe = original_pipeline(*args, **kwargs)
        original_execute = pipe.execute

        def execute(*args: Any, **kwargs: Any) -> Any:
            batches.append([command for command, _ in pipe.command_stack])
            return original_execute(*args, **kwargs)

        pipe.execute = execute
        return pipe

    with (
        patch.object(store.redis, "execute_command", side_effect=command),
        patch.object(store.redis, "pipeline", side_effect=pipeline),
    ):
        transfers.observe(store, "sw", live)
    return direct, batches


def seat_reads(commands: list[tuple[Any, ...]]) -> list[tuple[Any, ...]]:
    return [command for command in commands if command[0] == "HGETALL" and command[1].startswith(f"{PREFIX}:")]


@pytest.mark.feature("handoff-observe-occupants")
def test_observe_batches_the_historical_workload_once_per_distinct_seat(store: RedisStore) -> None:
    for index in range(62):
        store.redis.hset(store.seats.key(f"eng-{index}@sw"), mapping={"occupant": "successor", "generation": 2})
    rows = {
        str(index): json.dumps(
            {
                "id": str(index),
                "at": index,
                "seat": f"eng-{index % 62}@sw",
                "generation": 2 if index < 2 else 1,
                "successor": "successor" if index < 1222 else "",
                "binding": {"state": "pending"},
            }
        )
        for index in range(7480)
    }
    store.redis.hset(store.key("sw", "transfers"), mapping=rows)
    direct, batches = observe_commands(store, set())
    reads = [seat_reads(batch) for batch in batches if seat_reads(batch)]
    counts = {
        "synchronous_seat_reads": len(seat_reads(direct)),
        "batched_seat_reads": sum(map(len, reads)),
        "batches": len(reads),
    }
    assert counts == {"synchronous_seat_reads": 0, "batched_seat_reads": 62, "batches": 1}
    assert {command[1] for batch in reads for command in batch} == {
        store.seats.key(f"eng-{index}@sw") for index in range(62)
    }
    observed = transfers.list_transfers(store, "sw")
    assert [row["id"] for row in observed if row["binding"]["state"] == "absent"] == ["0", "1"]
    assert all(row["binding"] == {"state": "pending"} for row in observed[2:])


@pytest.mark.feature("handoff-observe-occupants")
def test_observe_refreshes_the_seat_snapshot_on_each_pass(store: RedisStore) -> None:
    seat = "eng-1@sw"
    store.seats.occupy(seat, "successor", 1)
    put_transfer(store, "old", seat, 1)
    direct, batches = observe_commands(store, set())
    old = transfers.get(store, "sw", "old")
    assert old["binding"]["state"] == "absent"
    assert not seat_reads(direct)
    assert sum(len(seat_reads(batch)) for batch in batches) == 1
    store.seats.occupy(seat, "successor", 2)
    put_transfer(store, "new", seat, 2)
    direct, batches = observe_commands(store, {"successor"})
    assert not seat_reads(direct)
    assert sum(len(seat_reads(batch)) for batch in batches) == 1
    assert transfers.get(store, "sw", "old") == old
    assert transfers.get(store, "sw", "new")["binding"]["state"] == "live"


@pytest.mark.parametrize("reason", ["empty", "no-successor", "live", "starting", "launching"])
@pytest.mark.feature("handoff-observe-occupants")
def test_observe_does_not_read_seats_without_eligible_transfers(store: RedisStore, reason: str) -> None:
    if reason != "empty":
        put_transfer(
            store,
            "transfer",
            "eng-1@sw",
            1,
            successor="" if reason == "no-successor" else "successor",
            binding="live" if reason == "live" else "pending",
        )
    if reason in ("starting", "launching"):
        store.put_agent("sw", AgentRecord("successor", "eng", "task", state=reason))
    direct, batches = observe_commands(store, set())
    assert not seat_reads(direct)
    assert not any(seat_reads(batch) for batch in batches)
