import base64
import json
from typing import Any

import pytest

from scripts.events.bus import StateConflict
from scripts.events.redis_state import WRITE_TRIES, AtomicStateStore, RedisStateStore
from tests.store_double import StoreDouble, StoreServer

pytestmark = pytest.mark.unit


@pytest.mark.feature("scheduler-atomic-state")
def test_another_writer_changing_the_bucket_cannot_starve_one_document() -> None:
    server = StoreServer()
    client = StoreDouble(server)
    other = StoreDouble(server)
    watched = RedisStateStore(client, "scheduler")
    atomic = AtomicStateStore(client, "scheduler")
    original = watched.create("mine", b"first")
    races: list[int] = []
    evals: list[int] = []
    begun: list[int] = []

    def racing(*command: Any) -> None:
        if command[0] == "WATCH":
            begun.append(1)
        elif command[0] == "EVAL" or (begun and command[0] == "HGET"):
            evals.extend([1] if command[0] == "EVAL" else [])
            begun.clear()
            races.append(int(other.incr(watched.revision_key)))

    server.on_command = racing
    with pytest.raises(StateConflict, match="kept changing"):
        watched.update("mine", b"second", original)
    assert len(races) == WRITE_TRIES
    written = atomic.update("mine", b"second", original)
    assert evals == [1]
    assert len(races) == WRITE_TRIES + 1
    assert written == races[-1] + 1
    assert [(entry.revision, entry.value) for entry in watched.watch("mine")] == [(written, b"second")]
    with pytest.raises(StateConflict, match="exists"):
        atomic.create("mine", b"replacement")
    with pytest.raises(StateConflict, match="is not at revision"):
        atomic.update("mine", b"stale", original)
    with pytest.raises(StateConflict, match="is not at revision"):
        atomic.delete("mine", original)
    assert atomic.delete("mine", written) == races[-1] + 1
    assert watched.get("mine") is None
    assert not list(watched.watch("mine"))


@pytest.mark.feature("scheduler-atomic-state")
def test_atomic_writes_preserve_row_bytes_projections_and_deletion() -> None:
    client = StoreDouble()
    legacy = RedisStateStore(client, "scheduler")
    store = AtomicStateStore(client, "scheduler", projection=lambda value: b"view:" + value)
    client.set(store.revision_key, "155242187")
    value = bytes(range(256))
    revision = store.create("one", value)
    assert revision == 155242188
    expected = json.dumps({"revision": revision, "value": base64.b64encode(value).decode()})
    assert client.hget(store.watch_key, "one") == expected
    client.rpush(store._history + "one", expected)
    read = legacy.get("one")
    assert read is not None and read.value == value
    view = legacy.get_projection("one")
    assert view is not None and view.value == b"view:" + value
    assert view.revision == revision
    second = store.create("two", b"")
    assert store.delete("one", revision) == second + 1
    assert store.get_projection("one") is None
    kept = legacy.get_projection("two")
    assert kept is not None and kept.value == b"view:"
    published = client.get(store._published)
    assert published is not None and int(published) == second + 1
    assert not client.exists(store._history + "one")


@pytest.mark.feature("scheduler-atomic-state")
def test_only_scheduler_constructors_choose_the_atomic_store(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.events import scheduler_state
    from scripts.hive import hive_state
    from scripts.swarm import seat_crons, store

    client = StoreDouble()
    monkeypatch.setattr(store, "redis_client", lambda: client)
    monkeypatch.setenv("AGENTIHOOKS_SCHEDULER_STATE_BACKEND", "redis")
    monkeypatch.setenv("AGENTIHOOKS_STATE_BACKEND", "redis")
    monkeypatch.delenv("AGENTIHOOKS_STATE_BUS_BUCKETS", raising=False)
    assert isinstance(scheduler_state.open_scheduler_state("scheduler-member"), AtomicStateStore)
    assert isinstance(seat_crons.document(store.RedisStore(client), "sw").state, AtomicStateStore)
    assert type(hive_state.records(client, "member")) is RedisStateStore
    assert type(hive_state.credentials(client, "fixture")) is RedisStateStore
