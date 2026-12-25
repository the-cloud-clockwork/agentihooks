import asyncio
import functools
import json
import random
from types import SimpleNamespace
from unittest import mock

import pytest

from scripts.events import nats, nats_payload, nats_state
from scripts.events.bus import StateConflict
from scripts.events.config import BusConfig
from scripts.events.subjects import subject
from tests.events import nats_server

pytestmark = pytest.mark.unit

HISTORY = 3
UPDATES = 8


@pytest.fixture
def bus(tmp_path):
    with nats_server.running(tmp_path / "jetstream") as url:
        opened = nats.open_bus(BusConfig(backend="nats", url=url))
        try:
            yield opened
        finally:
            opened.close()


def open_store(bus, scoped, monkeypatch):
    if scoped:
        monkeypatch.setattr(nats_state, "HISTORY", HISTORY, raising=False)
        store = nats_state.ScopedStateStore(bus, "crew", "reclaim")
        return store, store._stream, f"{subject('crew', 'state', 'reclaim')}._chunks.>"
    monkeypatch.setattr(nats, "KV_HISTORY", HISTORY)
    return bus.state("reclaim"), "KV_reclaim", "$KV.reclaim._chunks.>"


def chunk_bytes(bus, stream, pattern) -> int:
    info = bus._loop.run(bus._js.stream_info(stream, subjects_filter=pattern))
    names = info.state.subjects or {}
    return sum(len(bus._loop.run(bus._js.get_last_msg(stream, name)).data) for name in names)


def large(bus, seed):
    return random.Random(seed).randbytes(bus._nc.max_payload - nats_payload.KV_HEADER_BUDGET + 1)


@pytest.mark.timeout(5, method="thread", func_only=True)
@pytest.mark.parametrize("scoped", [False, True])
def test_repeated_large_updates_keep_only_chunks_of_retained_revisions(bus, scoped, monkeypatch):
    store, stream, pattern = open_store(bus, scoped, monkeypatch)
    neighbour = large(bus, "neighbour")
    store.create("neighbour", neighbour)
    single = chunk_bytes(bus, stream, pattern)
    values = [large(bus, index) for index in range(UPDATES + 1)]
    revisions = [store.create("deadlines", values[0])]
    for value in values[1:]:
        revisions.append(store.update("deadlines", value, revisions[-1]))
    stored = chunk_bytes(bus, stream, pattern)
    bound = (HISTORY + 1) * (len(values[0]) + nats_payload.KV_HEADER_BUDGET)
    assert stored <= bound, f"stored chunk bytes {stored} after {UPDATES} large updates exceed {bound}"
    assert stored == (HISTORY + 1) * single == 4 * 1047903
    retained = [(row.value, row.revision) for row in store.watch("deadlines")]
    assert retained == list(zip(values, revisions, strict=True))[-HISTORY:]
    assert store.get("deadlines").value == values[-1]
    assert store.get("neighbour").value == neighbour


@pytest.mark.parametrize("scoped", [False, True])
def test_a_refused_large_create_leaves_no_chunks_behind(bus, scoped, monkeypatch):
    store, stream, pattern = open_store(bus, scoped, monkeypatch)
    first = large(bus, "first")
    store.create("deadlines", first)
    before = chunk_bytes(bus, stream, pattern)
    with pytest.raises(StateConflict):
        store.create("deadlines", large(bus, "second"))
    assert chunk_bytes(bus, stream, pattern) == before
    assert store.get("deadlines").value == first


def test_a_stale_large_update_leaves_no_chunks_behind(bus, monkeypatch):
    store, stream, pattern = open_store(bus, False, monkeypatch)
    revision = store.create("deadlines", b"small")
    current = store.update("deadlines", large(bus, "current"), revision)
    before = chunk_bytes(bus, stream, pattern)
    with pytest.raises(StateConflict):
        store.update("deadlines", large(bus, "stale"), revision)
    assert chunk_bytes(bus, stream, pattern) == before
    assert store.get("deadlines").revision == current


def test_future_revision_conflict_preserves_an_inflight_writer(bus, monkeypatch):
    store, stream, pattern = open_store(bus, False, monkeypatch)
    revision = store.create("deadlines", b"small")
    value = large(bus, "inflight")
    refused = large(bus, "future")

    async def overlap():
        limit = bus._nc.max_payload - nats_payload.KV_HEADER_BUDGET
        part = functools.partial(store._create_chunk, "deadlines")
        staged = await nats_payload.encode(part, value, limit, nats_payload.scope("deadlines", revision))
        before = await bus._js.stream_info(stream, subjects_filter=pattern)
        with pytest.raises(StateConflict):
            await store._write("deadlines", refused, revision + 100, "future revision")
        after = await bus._js.stream_info(stream, subjects_filter=pattern)
        assert after.state.bytes == before.state.bytes
        assert await nats_payload.decode(store._read_chunk, staged) == value
        return await store._kv.update("deadlines", staged, last=revision)

    current = bus._loop.run(overlap())
    assert store.get("deadlines").value == value
    assert store.get("deadlines").revision == current


def test_reclaim_purges_only_unreferenced_chunks_written_before_the_head():
    owner = nats_payload.scope("deadlines", 0).split(".")[0]
    pattern = f"pre._chunks.{owner}."
    subjects = {f"{pattern}{name}": 1 for name in ("3.kept.0", "3.kept.1", "4.gone.0", "4.gone.1", "5.flight.0")}
    js = SimpleNamespace(
        stream_info=mock.AsyncMock(return_value=SimpleNamespace(state=SimpleNamespace(subjects=subjects))),
        purge_stream=mock.AsyncMock(),
    )
    referenced = nats_payload.PAGED + json.dumps([f"{owner}.3.kept", 2]).encode()
    history = mock.AsyncMock(return_value=[b"plain", b"", referenced, referenced])
    asyncio.run(nats_payload.reclaim(js, "stream", "pre.", "deadlines", history, 5))
    js.stream_info.assert_awaited_once_with("stream", subjects_filter=f"{pattern}>")
    assert js.purge_stream.await_args_list == [
        mock.call("stream", subject=f"{pattern}4.gone.0"),
        mock.call("stream", subject=f"{pattern}4.gone.1"),
    ]


def test_reclaim_skips_history_when_no_chunk_precedes_the_head():
    owner = nats_payload.scope("deadlines", 7).split(".")[0]
    state = SimpleNamespace(subjects={f"p._chunks.{owner}.7.x.0": 1})
    js = SimpleNamespace(
        stream_info=mock.AsyncMock(return_value=SimpleNamespace(state=state)),
        purge_stream=mock.AsyncMock(),
    )
    history = mock.AsyncMock()
    asyncio.run(nats_payload.reclaim(js, "s", "p.", "deadlines", history, 7))
    state.subjects = None
    asyncio.run(nats_payload.reclaim(js, "s", "p.", "deadlines", history, 9))
    history.assert_not_awaited()
    js.purge_stream.assert_not_awaited()


def test_chunk_scopes_separate_keys_and_bases():
    assert nats_payload.scope("a", 1) == f"{nats_payload.scope('a', 0).split('.')[0]}.1"
    assert nats_payload.scope("a", 0) != nats_payload.scope("b", 0)
    assert len(nats_payload.scope("a", 0).split(".")[0]) == 32


@pytest.mark.parametrize("value", [b"plain", nats_payload.COMPRESSED + b"compressed"])
def test_discard_keeps_nonpaged_values(value):
    js = SimpleNamespace(purge_stream=mock.AsyncMock())
    asyncio.run(nats_payload.discard(js, "stream", "pre.", value))
    js.purge_stream.assert_not_awaited()


def test_discard_removes_only_the_failed_write_token():
    js = SimpleNamespace(purge_stream=mock.AsyncMock())
    value = nats_payload.PAGED + json.dumps(["owner.42.failed", 3]).encode()
    asyncio.run(nats_payload.discard(js, "stream", "pre.", value))
    js.purge_stream.assert_awaited_once_with("stream", subject="pre._chunks.owner.42.failed.>")


def test_history_visits_each_sequence_and_preserves_empty_values():
    held = [SimpleNamespace(seq=1, data=b"first"), SimpleNamespace(seq=4, data=None), nats_payload.NotFoundError]
    js = SimpleNamespace(get_msg=mock.AsyncMock(side_effect=held))
    assert asyncio.run(nats_payload.history(js, "stream", "key")) == [b"first", b""]
    assert js.get_msg.await_args_list == [mock.call("stream", seq=seq, subject="key", next=True) for seq in (1, 2, 5)]


PART_WRITERS = [
    (nats.NatsStateStore, SimpleNamespace(_js="js", _bucket="b"), "$KV.b.chunk", "KV_b"),
    (
        nats_state.ScopedStateStore,
        SimpleNamespace(_root=SimpleNamespace(_js="js"), _stream="S", _subject=lambda key: f"p.{key}"),
        "p.chunk",
        "S",
    ),
]


@pytest.mark.feature("state-part-names-key")
@pytest.mark.parametrize("code", [10071, 10164])
@pytest.mark.parametrize(("store_type", "store", "subject_name", "stream"), PART_WRITERS)
def test_a_losing_chunk_create_returns_quietly(store_type, store, subject_name, stream, code, monkeypatch):
    lost = nats.APIError(code=400, err_code=code, description="wrong last sequence")
    publish = mock.AsyncMock(side_effect=[None, lost])
    monkeypatch.setattr(nats_payload, "publish", publish)
    assert asyncio.run(store_type._create_chunk(store, "a key/1", "chunk", b"first")) is None
    assert asyncio.run(store_type._create_chunk(store, "a key/1", "chunk", b"second")) is None
    headers = {"Nats-Expected-Last-Subject-Sequence": "0", "AgentiHooks-State-Key": "a%20key%2F1"}
    assert publish.await_args_list == [
        mock.call("js", subject_name, data, stream=stream, headers=headers) for data in (b"first", b"second")
    ]


@pytest.mark.feature("state-part-names-key")
@pytest.mark.parametrize(("store_type", "store", "subject_name", "stream"), PART_WRITERS)
def test_a_chunk_create_that_fails_otherwise_is_raised(store_type, store, subject_name, stream, monkeypatch):
    refused = nats.APIError(code=503, err_code=10077, description="insufficient storage")
    monkeypatch.setattr(nats_payload, "publish", mock.AsyncMock(side_effect=refused))
    with pytest.raises(nats.APIError):
        asyncio.run(store_type._create_chunk(store, "key", "chunk", b"first"))


@pytest.mark.feature("state-part-names-key")
@pytest.mark.parametrize("key", ["plain", "a key/1", "ключ-π/100%", "%41"])
def test_the_key_a_part_names_reads_back_as_it_was_written(key):
    headers = nats_payload.part_headers(key)
    assert headers["AgentiHooks-State-Key"].isascii()
    assert nats_payload.named_key(headers) == key
    assert nats_payload.named_key({}) == ""
    assert nats_payload.named_key({"AgentiHooks-State-Key": "ключ"}) == ""


def test_scoped_reclaim_compares_local_sequences_after_migration():
    reclaim = mock.AsyncMock()
    write = mock.AsyncMock(return_value=109)
    store = SimpleNamespace(
        _root=SimpleNamespace(_nc=SimpleNamespace(max_payload=2048), _js=SimpleNamespace(_prefix="$JS.API")),
        _create_chunk=mock.AsyncMock(),
        _write_raw=write,
        _revision_base=100,
        _reclaim=reclaim,
    )
    assert asyncio.run(nats_state.ScopedStateStore._write(store, "key", b"small", 3)) == 109
    write.assert_awaited_once_with("key", b"small", 3)
    reclaim.assert_awaited_once_with("key", 9)


def test_paged_tokens_use_a_fixed_nonce_budget(monkeypatch):
    nonce = mock.Mock(return_value="nonce")
    monkeypatch.setattr(nats_payload.secrets, "token_hex", nonce)
    write = mock.AsyncMock()
    value = bytes(range(256)) * 8
    encoded = asyncio.run(nats_payload.encode(write, value, 128, "owner.3"))
    nonce.assert_called_once_with(16)
    token, count = json.loads(encoded[len(nats_payload.PAGED) :])
    assert token == "owner.3.nonce"
    assert count == write.await_count
    assert [call.args[0] for call in write.await_args_list] == [f"_chunks.owner.3.nonce.{i}" for i in range(count)]


@pytest.mark.parametrize("scoped", [False, True])
def test_a_writer_that_stopped_leaves_no_parts_once_its_key_is_written_again(bus, scoped, monkeypatch):
    store, stream, pattern = open_store(bus, scoped, monkeypatch)
    revision = store.create("deadlines", b"small")
    limit = bus._nc.max_payload - nats_payload.KV_HEADER_BUDGET
    scope = nats_payload.scope("deadlines", revision)
    part = functools.partial(store._create_chunk, "deadlines")
    bus._loop.run(nats_payload.encode(part, large(bus, "crashed"), limit, scope))
    assert chunk_bytes(bus, stream, pattern) > 0
    store.update("deadlines", b"next", revision)
    assert chunk_bytes(bus, stream, pattern) == 0
