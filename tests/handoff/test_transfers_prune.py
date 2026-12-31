import json
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.handoff import transfers
from scripts.swarm.store import AgentRecord, RedisStore
from scripts.tick.steps.agents import _transfers
from tests.store_double import StoreDouble

WINDOW = 7 * 86400 * 1000
NOW = 2 * WINDOW
OLD = NOW - WINDOW - 1


@pytest.fixture
def store() -> RedisStore:
    return RedisStore(StoreDouble())


def put(store: RedisStore, name: str, state: str = "live", stamp: Any = OLD, **extra: Any) -> dict[str, Any]:
    row = {
        "id": name,
        "seat": f"{name}@sw",
        "task": "task",
        "at": 1,
        "predecessor": "old",
        "successor": "",
        "handoff": "kept handoff",
        "next": "continue",
        "continuity": {"state": "pending"},
        "binding": {"state": state, "at": stamp},
        **extra,
    }
    with store.redis.pipeline() as pipe:
        transfers._write(pipe, store, "sw", row)
        pipe.execute()
    return row


def ids(store: RedisStore) -> set[str]:
    return set(store.redis.hkeys(store.key("sw", "transfers")))


def wrapper(store: RedisStore) -> list[str] | None:
    tick = SimpleNamespace(transfers=transfers, skip_refused=lambda fn, *args: fn(*args))
    values = {"store": store, "slug": "sw", "runtime": SimpleNamespace(live_names=lambda: set())}
    return _transfers(tick, values.__getitem__)


@pytest.mark.feature("swarm-handoff-transfer-prune")
def test_wrapper_keeps_pending_recent_agent_and_restore_rows(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(transfers, "now_ms", lambda: NOW)
    put(store, "pending", "pending")
    put(store, "recent", stamp=NOW)
    put(store, "predecessor", predecessor="current")
    put(store, "successor", successor="current")
    put(store, "restored")
    store.put_agent("sw", AgentRecord("current", "eng", "task", seat="current@sw"))
    store.put_restored("sw", [{"transfer": "restored"}])
    before = store.redis.hgetall(store.key("sw", "transfers"))
    wrapper(store)
    assert store.redis.hgetall(store.key("sw", "transfers")) == before


@pytest.mark.parametrize("state", ["live", "absent"])
@pytest.mark.feature("swarm-handoff-transfer-prune")
def test_prune_removes_only_old_ended_rows(store: RedisStore, state: str) -> None:
    put(store, "ended", state)
    put(store, "boundary", state, NOW - WINDOW)
    put(store, "pending", "pending")
    put(store, "recent", state, NOW)
    put(store, "missing", state, None)
    put(store, "invalid", state, "unknown")
    put(store, "predecessor", state, predecessor="current")
    put(store, "successor", state, successor="current")
    put(store, "restored", state)
    store.put_agent("sw", AgentRecord("current", "eng", "task", seat="current@sw"))
    store.put_restored("sw", [{"transfer": "restored"}])
    before = ids(store)
    assert transfers.prune(store, "sw", NOW) == ["removed 1 handoff transfers"]
    assert ids(store) == before - {"ended"}


@pytest.mark.feature("swarm-handoff-transfer-prune")
def test_rank_pages_bound_reads_and_deletions_and_finish_the_sweep(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(transfers, "PRUNE_BATCH", 5)
    for index in range(23):
        put(store, f"{index:02}", "pending" if index < 7 else "absent")
    read = store.redis.hmget
    reads = []

    def bounded(key: str, fields: Any, *args: Any) -> Any:
        if key == store.key("sw", "transfers"):
            reads.append(len(fields))
            assert len(fields) <= 5
        return read(key, fields, *args)

    full = store.redis.hgetall

    def whole(key: str, *args: Any, **kwargs: Any) -> Any:
        if key == store.key("sw", "transfers"):
            pytest.fail("pruning read the entire transfer hash")
        return full(key, *args, **kwargs)

    monkeypatch.setattr(store.redis, "hmget", bounded)
    monkeypatch.setattr(store.redis, "hgetall", whole)
    monkeypatch.setattr(store.redis, "hscan", whole)
    for _ in range(20):
        before = len(ids(store))
        transfers.prune(store, "sw", NOW)
        assert before - len(ids(store)) <= 5
    assert ids(store) == {f"{index:02}" for index in range(7)}
    assert reads and max(reads) <= 5


@pytest.mark.feature("swarm-handoff-transfer-prune")
def test_default_prune_batch_fits_record_limit_with_distinct_task_and_seat_indexes(store: RedisStore) -> None:
    ended = {f"ended-{index:04}" for index in range(503)}
    for index, name in enumerate(sorted(ended)):
        put(store, name, task=f"task-{index}", at=index + 1)
    put(store, "pending", "pending", at=0)
    put(store, "recent", stamp=NOW, at=0)
    put(store, "predecessor", predecessor="current", at=0)
    put(store, "successor", successor="current", at=0)
    put(store, "restored", at=0)
    store.put_agent("sw", AgentRecord("current", "eng", "task", seat="current@sw"))
    store.put_restored("sw", [{"transfer": "restored"}])
    retained = {"pending", "recent", "predecessor", "successor", "restored"}
    for _ in range((len(ended) + len(retained)) // transfers.PRUNE_BATCH + 2):
        before = ids(store)
        actions = transfers.prune(store, "sw", NOW)
        after = ids(store)
        removed = before - after
        assert retained <= after
        assert removed <= ended
        assert len(removed) <= transfers.PRUNE_BATCH
        assert actions == ([f"removed {len(removed)} handoff transfers"] if removed else [])
        if after == retained:
            break
    assert ids(store) == retained
    assert set(store.redis.zrange(transfers._index(store, "sw", "at"), 0, -1)) == retained
    assert store.redis.smembers(transfers._index(store, "sw", "seats")) == {f"{name}@sw" for name in retained}


@pytest.mark.feature("swarm-handoff-transfer-prune")
def test_prune_cleans_indexes_and_keeps_indexed_readers_consistent(store: RedisStore) -> None:
    put(store, "ended", "absent", successor="gone", seat="shared@sw", at=1)
    put(store, "kept", "pending", seat="shared@sw", at=2)
    put(store, "empty-seat")
    transfers.prune(store, "sw", NOW)
    assert ids(store) == {"kept"}
    for part in ("at", "task:task", "seat:shared@sw"):
        assert store.redis.zrange(transfers._index(store, "sw", part), 0, -1) == ["kept"]
    assert not store.redis.smembers(transfers._index(store, "sw", "unbound"))
    assert store.redis.smembers(transfers._index(store, "sw", "seats")) == {"shared@sw"}
    assert [row["id"] for row in transfers.latest_by_seat(store, "sw")] == ["kept"]
    latest = transfers.latest_for_seat(store, "sw", "task", "shared@sw")
    assert latest is not None and latest["id"] == "kept"
    assert transfers.last_handoff(store, "sw", "task") == "kept handoff"
    assert transfers._unbound(store, "sw") == []


@pytest.mark.feature("swarm-handoff-transfer-prune")
def test_a_concurrent_transfer_change_defers_the_prune(store: RedisStore, monkeypatch: pytest.MonkeyPatch) -> None:
    row = put(store, "ended")
    pipeline = store.redis.pipeline
    changed = False

    def raced(*args: Any, **kwargs: Any) -> Any:
        pipe = pipeline(*args, **kwargs)
        execute = pipe.execute

        def finish(*args: Any, **kwargs: Any) -> Any:
            nonlocal changed
            if not changed:
                changed = True
                row["binding"] = {"state": "pending"}
                store.redis.hset(store.key("sw", "transfers"), "ended", json.dumps(row))
            return execute(*args, **kwargs)

        pipe.execute = finish
        return pipe

    monkeypatch.setattr(store.redis, "pipeline", raced)
    assert transfers.prune(store, "sw", NOW) == []
    assert ids(store) == {"ended"}
    assert json.loads(store.redis.hget(store.key("sw", "transfers"), "ended"))["binding"] == {"state": "pending"}
    assert store.redis.zrange(transfers._index(store, "sw", "at"), 0, -1) == ["ended"]


@pytest.mark.feature("swarm-handoff-transfer-prune")
def test_wrapper_observes_then_prunes_and_returns_the_removal(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = []

    def observe(*args: Any) -> None:
        calls.append("observe")

    def prune(*args: Any) -> list[str]:
        calls.append("prune")
        return ["removed ended transfers"]

    monkeypatch.setattr(transfers, "observe", observe)
    monkeypatch.setattr(transfers, "prune", prune)
    assert wrapper(store) == ["removed ended transfers"]
    assert calls == ["observe", "prune"]


@pytest.mark.feature("swarm-handoff-pending-superseded")
@pytest.mark.parametrize("moved", [False, True])
def test_pending_attached_transfer_is_pruned_only_after_its_seat_moves(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch, moved: bool
) -> None:
    old = AgentRecord("sw-old", "eng", "t9", seat="eng-9@sw")
    new = AgentRecord("sw-new", "eng", "t9", seat=old.seat)
    store.seats.occupy(old.seat, old.name, 1)
    row = transfers.record(store, "sw", old, "recycle", "kept handoff", 2)
    store.seats.occupy(new.seat, new.name, 3)
    monkeypatch.setattr(transfers, "now_ms", lambda: 4)
    transfers.attach(store, "sw", new)
    if moved:
        store.seats.occupy(new.seat, "sw-later", 5)

    transfers.prune(store, "sw", NOW)

    assert (row["id"] not in ids(store)) is moved
    if not moved:
        assert transfers.last_handoff(store, "sw", "t9") == "kept handoff"


@pytest.mark.feature("swarm-handoff-pending-superseded")
@pytest.mark.parametrize("occupied_at", [1, 3])
def test_pending_unattached_transfer_requires_proven_later_occupancy(store: RedisStore, occupied_at: int) -> None:
    old = AgentRecord("sw-old", "eng", "t9", seat="eng-9@sw")
    row = transfers.record(store, "sw", old, "recycle", "kept handoff", 2)
    store.seats.occupy(old.seat, "sw-later", occupied_at)

    transfers.prune(store, "sw", NOW)

    assert (row["id"] not in ids(store)) is (occupied_at > row["at"])


@pytest.mark.feature("swarm-handoff-pending-superseded")
@pytest.mark.parametrize("protected", ["current", "unknown", "agent", "restore"])
def test_pending_transfer_current_unknown_and_recovery_guards_are_kept(store: RedisStore, protected: str) -> None:
    old = AgentRecord("sw-old", "eng", "t9", seat="eng-9@sw")
    row = transfers.record(store, "sw", old, "recycle", "kept handoff", 2)
    if protected == "current":
        store.seats.occupy(old.seat, old.name, 3)
    elif protected != "unknown":
        store.seats.occupy(old.seat, "sw-later", 3)
    if protected == "agent":
        store.put_agent("sw", old)
    elif protected == "restore":
        store.put_restored("sw", [{"name": old.name, "transfer": row["id"]}])

    transfers.prune(store, "sw", NOW)

    assert transfers.get(store, "sw", row["id"]) is not None


@pytest.mark.feature("swarm-handoff-pending-superseded")
@pytest.mark.parametrize("history", ["note", "outside-tail"])
def test_pending_transfer_requires_occupancy_proof_in_a_bounded_history_tail(store: RedisStore, history: str) -> None:
    old = AgentRecord("sw-old", "eng", "t9", seat="eng-9@sw")
    row = transfers.record(store, "sw", old, "recycle", "kept handoff", 2)
    store.seats.occupy(old.seat, "sw-later", 1 if history == "note" else 3)
    for at in range(4, 44):
        store.seats.note(old.seat, "observed", "unchanged occupant", at)

    transfers.prune(store, "sw", NOW)

    assert row["id"] in ids(store)


@pytest.mark.feature("swarm-handoff-pending-superseded")
def test_superseded_pending_prune_cleans_indexes_and_keeps_current_handoff(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    old = AgentRecord("sw-old", "eng", "t9", seat="eng-9@sw")
    successor = AgentRecord("sw-next", "eng", "t9", seat=old.seat)
    store.seats.occupy(old.seat, old.name, 1)
    removed = transfers.record(store, "sw", old, "recycle", "old handoff", 2)
    store.seats.occupy(successor.seat, successor.name, 3)
    monkeypatch.setattr(transfers, "now_ms", lambda: 4)
    transfers.attach(store, "sw", successor)
    current = AgentRecord("sw-current", "eng", "t9", seat=old.seat)
    store.seats.occupy(current.seat, current.name, 5)
    kept = transfers.record(store, "sw", current, "recycle", "current handoff", 6)

    transfers.prune(store, "sw", NOW)

    assert ids(store) == {kept["id"]}
    for part in ("at", "task:t9", f"seat:{old.seat}"):
        assert store.redis.zrange(transfers._index(store, "sw", part), 0, -1) == [kept["id"]]
    assert removed["id"] not in store.redis.smembers(transfers._index(store, "sw", "unbound"))
    latest = transfers.latest_for_seat(store, "sw", "t9", old.seat)
    assert latest is not None
    assert latest["id"] == kept["id"]
    assert transfers.last_handoff(store, "sw", "t9") == "current handoff"


@pytest.mark.feature("swarm-handoff-pending-superseded")
def test_pending_prune_sweeps_bounded_pages_past_current_rows(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(transfers, "PRUNE_BATCH", 2)
    old = AgentRecord("sw-old", "eng", "t9", seat="eng-9@sw")
    for at in range(1, 4):
        transfers.record(store, "sw", old, "recycle", "old handoff", at)
    current = AgentRecord("sw-current", "eng", "t9", seat=old.seat)
    store.seats.occupy(current.seat, current.name, 4)
    kept = transfers.record(store, "sw", current, "recycle", "current handoff", 5)

    for _ in range(3):
        before = len(ids(store))
        transfers.prune(store, "sw", NOW)
        assert before - len(ids(store)) <= 2

    assert ids(store) == {kept["id"]}
