"""No write lists the names of its store; the hub's poll alone removes the parts of large values nobody names."""

import datetime
import random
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
    return bus._loop.run(nats_payload.encode(store._create_chunk, _large(bus, key), limit, scope))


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
