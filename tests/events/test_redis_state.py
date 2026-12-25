import pytest

from scripts.events.redis_state import AtomicStateStore, RedisStateStore

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("store_type", [RedisStateStore, AtomicStateStore])
def test_a_guarded_transaction_aborts_when_the_bucket_changes(store_type: type[RedisStateStore]) -> None:
    import fakeredis

    from scripts.storage.errors import Changed

    client = fakeredis.FakeRedis(decode_responses=True)
    states = store_type(client, "probe", prefix="fixture")
    states.create("doc", b"1")
    with client.pipeline() as pipe:
        states.guard(pipe)
        entry = states.get("doc")
        assert entry is not None
        states.update("doc", b"2", entry.revision)
        pipe.multi()
        pipe.set("probe", "1")
        with pytest.raises(Changed):
            pipe.execute()
    assert client.get("probe") is None


@pytest.mark.feature("unread-redis-keys")
@pytest.mark.parametrize("store_type", [RedisStateStore, AtomicStateStore])
def test_writes_keep_the_current_value_alone_and_no_history_list(store_type: type[RedisStateStore]) -> None:
    import base64
    import json

    import fakeredis

    from scripts.events.bus import StateConflict

    client = fakeredis.FakeRedis(decode_responses=True)
    states = store_type(client, "probe", prefix="fixture")
    revision = states.create("doc", b"first")
    revision = states.update("doc", b"second", revision)
    revision = states.update("doc", b"third", revision)
    with client.pipeline() as pipe:
        pipe.multi()
        states.queue_write(pipe, "moved", b"queued", revision)
        pipe.execute()
    assert [(row.revision, row.value) for row in states.watch("doc")] == [(3, b"third")]
    assert [(row.revision, row.value) for row in states.watch("doc", 3)] == [(3, b"third")]
    assert list(states.watch("doc", 4)) == []
    current = client.hget("fixture:state:probe:current", "doc")
    assert isinstance(current, str)
    assert json.loads(current) == {"revision": 3, "value": base64.b64encode(b"third").decode()}
    with pytest.raises(StateConflict):
        states.update("doc", b"conflict", 1)
    entry = states.get("doc")
    assert entry is not None
    assert entry.value == b"third"
    assert sorted(client.keys("*")) == ["fixture:state:probe:current", "fixture:state:probe:revision"]


@pytest.mark.feature("hive-credentials-prune")
@pytest.mark.parametrize("store_type", [RedisStateStore, AtomicStateStore])
def test_a_delete_removes_the_field_and_its_history_and_moves_the_revision(store_type: type[RedisStateStore]) -> None:
    import fakeredis

    client = fakeredis.FakeRedis(decode_responses=True)
    states = store_type(client, "probe", prefix="fixture")
    revision = states.update("doc", b"second", states.create("doc", b"first"))
    states.create("other", b"kept")
    client.rpush("fixture:state:probe:history:doc", "a revision an earlier release kept")

    deleted = states.delete("doc", revision)

    assert deleted == revision + 2
    assert client.get("fixture:state:probe:revision") == str(deleted)
    assert not client.hexists("fixture:state:probe:current", "doc")
    assert not client.exists("fixture:state:probe:history:doc")
    assert states.get("doc") is None
    other = states.get("other")
    assert other is not None and other.value == b"kept"
    assert states.create("doc", b"again") == deleted + 1


@pytest.mark.feature("hive-credentials-prune")
@pytest.mark.parametrize("stale", [True, False])
@pytest.mark.parametrize("store_type", [RedisStateStore, AtomicStateStore])
def test_a_delete_at_a_stale_or_missing_revision_is_refused_and_changes_nothing(
    store_type: type[RedisStateStore], stale: bool
) -> None:
    import fakeredis

    from scripts.events.bus import StateConflict

    client = fakeredis.FakeRedis(decode_responses=True)
    states = store_type(client, "probe", prefix="fixture")
    first = states.create("doc", b"first")
    latest = states.update("doc", b"second", first)

    with pytest.raises(StateConflict):
        states.delete("doc" if stale else "absent", first if stale else latest)

    doc = states.get("doc")
    assert doc is not None and doc.value == b"second"
    assert client.get("fixture:state:probe:revision") == str(latest)


@pytest.mark.parametrize("deadline", [1.0, float("inf")])
def test_a_write_that_keeps_losing_its_watch_stops_at_the_first_loss_once_a_deadline_is_set(deadline: float) -> None:
    import fakeredis

    from scripts.events.bus import StateConflict
    from scripts.events.redis_state import WRITE_TRIES
    from scripts.events.state import WRITE_DEADLINE

    client = fakeredis.FakeRedis(decode_responses=True)
    races: list[bytes] = []

    def racing(value: bytes) -> bytes:
        races.append(value)
        client.incr("fixture:state:probe:revision")
        return value

    states = RedisStateStore(client, "probe", prefix="fixture", projection=racing)
    token = WRITE_DEADLINE.set(deadline)
    try:
        with pytest.raises(StateConflict, match=r"^state key 'doc' kept changing$"):
            states.create("doc", b"1")
    finally:
        WRITE_DEADLINE.reset(token)
    assert races == [b"1"] * (WRITE_TRIES if deadline == float("inf") else 1)
    assert client.hget("fixture:state:probe:current", "doc") is None
