"""Prune removes the transfer rows whose binding ended past the retention window, one scan page a call, and keeps every
row a pass, a current agent or a restore decision may still read."""

from typing import Any

import pytest

from scripts.handoff import transfers
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from tests.handoff.transfer_rows import DAY, DOC, NOW, put_row

pytestmark = pytest.mark.unit


@pytest.fixture
def store() -> RedisStore:
    import fakeredis

    found = RedisStore(fakeredis.FakeRedis(decode_responses=True))
    found.create(SwarmConfig("sw", "/repo", 1, 0))
    return found


def _ids(store: RedisStore) -> set[str]:
    return set(store.redis.hkeys(store.key("sw", "transfers")))


def _counted(store: RedisStore, monkeypatch: pytest.MonkeyPatch) -> list[tuple[Any, ...]]:
    """Every round trip the store's client makes from now on: a command, or one pipeline execution."""
    from redis.client import Pipeline

    trips: list[tuple[Any, ...]] = []
    direct = store.redis.execute_command
    batched, immediate = Pipeline.execute, Pipeline.immediate_execute_command

    def command(*args: Any, **kwargs: Any) -> Any:
        trips.append(args[:2])
        return direct(*args, **kwargs)

    def pipeline(pipe: Any, *args: Any, **kwargs: Any) -> Any:
        trips.append(("PIPELINE",))
        return batched(pipe, *args, **kwargs)

    def watched(pipe: Any, *args: Any, **kwargs: Any) -> Any:
        trips.append(args[:2])
        return immediate(pipe, *args, **kwargs)

    monkeypatch.setattr(store.redis, "execute_command", command)
    monkeypatch.setattr(Pipeline, "execute", pipeline)
    monkeypatch.setattr(Pipeline, "immediate_execute_command", watched)
    return trips


@pytest.mark.feature("swarm-handoff-transfer-prune")
def test_prune_removes_rows_whose_binding_ended_past_the_window_and_keeps_every_guarded_row(store: RedisStore) -> None:
    store.put_agent("sw", AgentRecord("sw-held-a", "eng", "t8"))
    store.put_agent("sw", AgentRecord("sw-held-b", "eng", "t8"))
    store.put_restored("sw", [{"name": "sw-gone-b", "transfer": "named"}])
    edge = NOW - transfers.PRUNE_AFTER_MS
    put_row(store, "live", "live", edge - 1)
    put_row(store, "absent", "absent", edge - 1)
    kept = {
        put_row(store, "pending", "pending", 1, successor=""),
        put_row(store, "attached", "pending", 1),
        put_row(store, "edge", "live", edge),
        put_row(store, "recent", "absent", NOW - DAY),
        put_row(store, "succeeded", "live", 1, successor="sw-held-b"),
        put_row(store, "handed", "absent", 1, predecessor="sw-held-a"),
        put_row(store, "named", "live", 1),
    }

    assert transfers.prune(store, "sw", NOW) == ["removed 2 ended handoff transfers"]
    assert _ids(store) == kept
    assert transfers.prune(store, "sw", NOW) == []
    assert not store.redis.exists(store.key("sw", "transfers", "prune"))


@pytest.mark.feature("swarm-handoff-transfer-prune")
def test_a_successor_still_an_agent_reads_and_confirms_its_old_bound_handoff_after_a_prune(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    old = AgentRecord("sw-old", "eng", "t9", seat="eng-9@sw", state="finished")
    store.seats.occupy(old.seat, old.name, 1)
    row = transfers.record(store, "sw", old, "recycle", DOC, 1)
    new = AgentRecord("sw-new", "eng", "t9", seat="eng-9@sw", launched_at=2)
    store.put_agent("sw", new)
    store.seats.occupy(new.seat, new.name, 2)
    transfers.attach(store, "sw", new)
    monkeypatch.setattr(transfers, "now_ms", lambda: 1)
    transfers.observe(store, "sw", {new.name})
    assert transfers.get(store, "sw", row["id"])["binding"] == {"state": "live", "at": 1, "session": new.name}

    transfers.prune(store, "sw", NOW)

    assert transfers.last_handoff(store, "sw", "t9") == DOC
    confirmed = transfers.confirm(store, "sw", row["id"], new, transfers.first_next(DOC), NOW)
    assert confirmed["continuity"]["state"] == "confirmed"


@pytest.mark.feature("swarm-handoff-transfer-prune")
def test_prune_removes_at_most_one_batch_a_call_and_sweeps_the_whole_hash_across_calls(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(transfers, "PRUNE_BATCH", 4)
    for number in range(30):
        put_row(store, f"ended{number:02d}", "live", 1)
        put_row(store, f"pending{number:02d}", "pending", 1, successor="")
    sizes = [len(_ids(store))]

    for _ in range(60):
        transfers.prune(store, "sw", NOW)
        sizes.append(len(_ids(store)))

    assert all(before - after <= 4 for before, after in zip(sizes, sizes[1:]))
    assert _ids(store) == {f"pending{number:02d}" for number in range(30)}


@pytest.mark.feature("swarm-handoff-transfer-prune")
def test_prune_makes_the_same_round_trips_however_many_rows_the_hash_holds(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(transfers, "PRUNE_BATCH", 4)
    for number in range(3):
        put_row(store, f"small{number}", "live", 1)
    trips = _counted(store, monkeypatch)
    transfers.prune(store, "sw", NOW)
    small = list(trips)
    for number in range(200):
        put_row(store, f"large{number:03d}", "live", 1)
    start = len(trips)

    transfers.prune(store, "sw", NOW)

    assert len(trips) - start == len(small)
    assert ("HGETALL", store.key("sw", "transfers")) not in small + trips[start:]
