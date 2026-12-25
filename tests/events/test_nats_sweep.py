"""No write lists the names of its store; the hub's poll alone removes the parts of large values nobody names."""

import datetime
import functools
import json
import random
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from scripts.events import nats, nats_payload
from scripts.events.config import BusConfig
from scripts.events.request_counts import RequestCounts
from scripts.events.subjects import subject
from scripts.hive import nats_grant
from scripts.hub.record_sweep import RecordSweep
from scripts.inbox import record_sweep
from scripts.inbox.bus import Message, SeatInbox
from tests.events import nats_server
from tests.hive.test_nats_grant import _signed
from tests.hive.test_nats_grant import signer as signer

pytestmark = pytest.mark.unit


def _message(bus: Any) -> Callable[[], Any]:
    inbox = SeatInbox(bus, "crew")
    return lambda: inbox.send("eng-1@crew", Message("m1", "alice", "hello"))


def _root_key(bus: Any) -> Callable[[], Any]:
    store = bus.state("hub-timers")
    return lambda: store.create("key", b"small")


@pytest.mark.feature("state-part-sweep")
@pytest.mark.parametrize(("opened", "requests"), [(_message, 4), (_root_key, 2)])
def test_the_first_write_of_a_program_lists_no_names(
    tmp_path: Path, opened: Callable[[Any], Callable[[], Any]], requests: int
) -> None:
    with nats_server.running(tmp_path / "jetstream") as url:
        bus: Any = nats.open_bus(BusConfig(backend="nats", url=url, scoped=True))
        try:
            write = opened(bus)
            counts = RequestCounts(tmp_path / "counts")
            counts.attach(bus._nc)
            write()
            asked = {row["subject"]: row["requests"] for row in counts.take()}
        finally:
            bus.close()
    lists = [about for about in asked if about.startswith("STREAM.INFO") and "_chunks." not in about]
    assert not lists, f"{sum(asked.values())} requests: {asked}"
    assert sum(asked.values()) == requests, asked


@pytest.fixture
def hub(signer: Any, monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    """A bus with the login a live hub has, whose poll sweeps no records."""
    login = _signed(signer, "hub", nats_grant.controller_claims())
    bus: Any = nats.open_bus(BusConfig(backend="nats", url=signer.url, scoped=True, credentials=login))
    monkeypatch.setenv("AGENTIHOOKS_BUS", "nats")
    monkeypatch.setattr(record_sweep, "Sweeps", MagicMock())
    try:
        yield bus
    finally:
        bus.close()


def _large(bus: Any, seed: str) -> bytes:
    return random.Random(seed).randbytes(bus._nc.max_payload)


def _staged(bus: Any, store: Any, key: str, revision: int) -> bytes:
    """What a writer that stops before it stores its key leaves behind."""
    limit = bus._nc.max_payload - nats_payload.KV_HEADER_BUDGET
    scope = nats_payload.scope(key, revision)
    return bus._loop.run(
        nats_payload.encode(functools.partial(store._create_chunk, key), _large(bus, key), limit, scope)
    )


def _poll(bus: Any, may_go_on: Callable[[], bool] = lambda: True) -> None:
    """What a hub that has just started does in its first poll."""
    RecordSweep(bus).poll(may_go_on)


def _held(bus: Any, store: Any, staged: bytes) -> bool:
    try:
        bus._loop.run(nats_payload.decode(store._read_chunk, staged))
    except (ValueError, nats.KeyNotFoundError):
        return False
    return True


@pytest.mark.feature("state-part-sweep")
@pytest.mark.parametrize("scoped", [False, True])
def test_the_hub_removes_the_old_parts_no_value_names(hub: Any, scoped: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    store = hub.for_swarm("crew").state("inbox") if scoped else hub.state("hub-timers")
    kept = _large(hub, "kept")
    store.create("kept", kept)
    revision = store.create("small", b"small")
    crashed = [_staged(hub, store, "small", revision), _staged(hub, store, "never", 0)]

    _poll(hub)
    assert [_held(hub, store, parts) for parts in crashed] == [True, True]
    monkeypatch.setattr(nats_payload, "IDLE", datetime.timedelta())
    _poll(hub, lambda: False)
    assert [_held(hub, store, parts) for parts in crashed] == [True, True]
    _poll(hub)
    assert [_held(hub, store, parts) for parts in crashed] == [False, False]
    assert (store.get("kept").value, store.get("small").value) == (kept, b"small")


@pytest.mark.feature("state-part-sweep")
def test_a_stream_that_is_still_imported_keeps_its_parts(hub: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.events.nats_state import ScopedStateStore

    store = ScopedStateStore(hub, "crew", "inbox", importing=True)
    parts = _staged(hub, store, "key", 0)
    monkeypatch.setattr(nats_payload, "IDLE", datetime.timedelta())
    _poll(hub)
    assert _held(hub, store, parts)


@pytest.mark.feature("state-part-sweep")
def test_a_stream_that_fails_is_named_and_the_next_one_is_still_swept(
    hub: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.events import nats_batch

    first, second = hub.state("hub-leases"), hub.state("hub-timers")
    parts = {store: _staged(hub, store, "never", 0) for store in (first, second)}
    monkeypatch.setattr(nats_payload, "IDLE", datetime.timedelta())
    listed = nats_batch.subjects_under

    async def broken(js: Any, stream: str, wildcard: str) -> list[str]:
        if stream == "KV_hub-leases":
            raise nats_batch.BusTimeout
        return await listed(js, stream, wildcard)

    monkeypatch.setattr(nats_batch, "subjects_under", broken)
    _poll(hub)
    assert _held(hub, first, parts[first])
    assert not _held(hub, second, parts[second])
    shown = capsys.readouterr()
    assert "part sweep: KV_hub-leases failed" in shown.err
    assert "part sweep: KV_hub-timers removed 2 parts" in shown.out


@pytest.mark.feature("state-part-sweep")
def test_a_part_that_went_since_it_was_listed_does_not_end_the_sweep(hub: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.events import nats_batch

    store = hub.for_swarm("crew").state("inbox")
    _staged(hub, store, "never", 0)
    parts = f"{subject('crew', 'state', 'inbox')}._chunks.>"
    first, last = sorted(hub._loop.run(nats_batch.subjects_under(hub._js, store._stream, parts)))
    hub._loop.run(hub._js.delete_msg(store._stream, hub._loop.run(hub._js.get_last_msg(store._stream, first)).seq))
    whole_group = f"{parts.removesuffix('>')}{nats_payload.scope('gone', 0)}.{'0' * 32}.0"
    listed = nats_batch.subjects_under

    async def as_before(js: Any, stream: str, wildcard: str) -> list[str]:
        found = await listed(js, stream, wildcard)
        return [whole_group, first, *found] if stream == store._stream else found

    with monkeypatch.context() as patched:
        patched.setattr(nats_batch, "subjects_under", as_before)
        patched.setattr(nats_payload, "IDLE", datetime.timedelta())
        _poll(hub)
    assert last not in hub._loop.run(listed(hub._js, store._stream, parts))


KEY_HEADER = "AgentiHooks-State-Key"
PAGE = 100_000


def _opened(bus: Any, scoped: bool) -> tuple[Any, str, str]:
    """A store with its stream and what the names of its keys begin with."""
    if scoped:
        store = bus.for_swarm("crew").state("inbox")
        return store, store._stream, f"{subject('crew', 'state', 'inbox')}."
    return bus.state("hub-timers"), "KV_hub-timers", "$KV.hub-timers."


def _filters(bus: Any, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The subject filter of every stream state question the bus sends from here on."""
    asked: list[str] = []
    request = bus._nc.request

    async def heard(about: str, payload: bytes = b"", **options: Any) -> Any:
        if ".STREAM.INFO." in about and payload:
            asked.append(json.loads(payload).get("subjects_filter", ""))
        return await request(about, payload, **options)

    monkeypatch.setattr(bus._nc, "request", heard)
    return asked


def _written_before(bus: Any, store: Any, scoped: bool, key: str) -> tuple[bytes, bytes]:
    """A large value whose parts name no key, as a build before the key header stored it, with what its key holds."""
    limit = bus._nc.max_payload - nats_payload.KV_HEADER_BUDGET

    async def part(name: str, data: bytes) -> None:
        await (store._write_raw(name, data, 0) if scoped else store._kv.create(name, data))

    value = _large(bus, key)
    return value, bus._loop.run(nats_payload.encode(part, value, limit, nats_payload.scope(key, 0)))


@pytest.mark.feature("state-part-names-key")
@pytest.mark.parametrize("scoped", [False, True])
def test_a_stored_part_names_its_key(hub: Any, scoped: bool) -> None:
    from scripts.events import nats_batch

    store, stream, prefix = _opened(hub, scoped)
    store.create("deadlines", _large(hub, "named"))
    names = hub._loop.run(nats_batch.subjects_under(hub._js, stream, f"{prefix}_chunks.>"))
    stored = [hub._loop.run(hub._js.get_last_msg(stream, name)).headers or {} for name in names]
    assert [headers.get(KEY_HEADER) for headers in stored] == ["deadlines", "deadlines"]


@pytest.mark.feature("state-part-names-key")
@pytest.mark.parametrize("scoped", [False, True])
def test_the_hub_asks_for_no_key_names_when_old_parts_name_their_key(
    hub: Any, scoped: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, _stream, _prefix = _opened(hub, scoped)
    kept = _large(hub, "kept")
    store.create("kept", kept)
    monkeypatch.setattr(nats_payload, "IDLE", datetime.timedelta())
    asked = _filters(hub, monkeypatch)
    _poll(hub)
    assert asked
    assert [wanted for wanted in asked if not wanted.endswith("._chunks.>")] == []
    assert store.get("kept").value == kept


@pytest.mark.feature("state-part-names-key")
def test_a_part_that_names_another_key_is_not_removed_on_that_key(hub: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    store, _stream, _prefix = _opened(hub, True)
    live = _large(hub, "live")
    limit = hub._nc.max_payload - nats_payload.KV_HEADER_BUDGET
    other = functools.partial(store._create_chunk, "other")
    paged = hub._loop.run(nats_payload.encode(other, live, limit, nats_payload.scope("live", 0)))
    hub._loop.run(store._write_raw("live", paged, 0))
    monkeypatch.setattr(nats_payload, "IDLE", datetime.timedelta())
    _poll(hub)
    assert store.get("live").value == live


@pytest.mark.feature("state-part-names-key")
@pytest.mark.parametrize("scoped", [False, True])
def test_the_hub_still_removes_old_parts_that_name_no_key(
    hub: Any, scoped: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, _stream, _prefix = _opened(hub, scoped)
    kept, held = _written_before(hub, store, scoped, "kept")
    hub._loop.run(store._write_raw("kept", held, 0) if scoped else store._kv.create("kept", held))
    _left, crashed = _written_before(hub, store, scoped, "left")
    monkeypatch.setattr(nats_payload, "IDLE", datetime.timedelta())
    _poll(hub)
    assert not _held(hub, store, crashed)
    assert store.get("kept").value == kept


@pytest.mark.feature("state-part-names-key")
@pytest.mark.timeout(240)
@pytest.mark.parametrize("named", [True, False])
def test_a_large_value_keeps_its_parts_in_a_stream_of_more_than_100000_names(
    hub: Any, named: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, stream, prefix = _opened(hub, True)

    async def some(begin: int) -> None:
        for index in range(begin, begin + 5000):
            await hub._nc.publish(f"{prefix}a.{index:06d}", b"1")
        await hub._nc.flush()

    for begin in range(0, PAGE + 5000, 5000):
        hub._loop.run(some(begin))
    ends = time.monotonic() + 120
    while hub._loop.run(hub._js.stream_info(stream)).state.messages < PAGE + 5000:
        assert time.monotonic() < ends, "the stream never held the small keys"
        time.sleep(0.2)
    if named:
        live = _large(hub, "zz")
        store.create("zz", live)
    else:
        live, held = _written_before(hub, store, True, "zz")
        hub._loop.run(store._write_raw("zz", held, 0))
    monkeypatch.setattr(nats_payload, "IDLE", datetime.timedelta())
    asked = _filters(hub, monkeypatch)
    _poll(hub)
    assert store.get("zz").value == live
    assert (f"{prefix}>" in asked) is not named


@pytest.mark.feature("state-part-names-key")
@pytest.mark.parametrize("scoped", [False, True])
def test_a_large_value_under_a_long_key_is_stored(hub: Any, scoped: bool) -> None:
    store, _stream, _prefix = _opened(hub, scoped)
    key, value = "k" * 1500, _large(hub, "long")
    store.create(key, value)
    assert store.get(key).value == value


@pytest.mark.feature("state-part-names-key")
def test_a_key_in_another_script_is_named_and_asks_for_no_key_names(hub: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.events import nats_batch

    store, stream, prefix = _opened(hub, True)
    key, kept = "ключ-π/100%", _large(hub, "script")
    store.create(key, kept)
    names = hub._loop.run(nats_batch.subjects_under(hub._js, stream, f"{prefix}_chunks.>"))
    stored = [hub._loop.run(hub._js.get_last_msg(stream, name)).headers or {} for name in names]
    assert [nats_payload.named_key(headers) for headers in stored] == [key, key]
    monkeypatch.setattr(nats_payload, "IDLE", datetime.timedelta())
    asked = _filters(hub, monkeypatch)
    _poll(hub)
    assert asked
    assert [wanted for wanted in asked if not wanted.endswith("._chunks.>")] == []
    assert store.get(key).value == kept
