"""The listings by wildcard while every key they list is written again before it was sent."""

import asyncio
from collections.abc import Awaitable, Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from scripts.events import legacy_inbox, nats
from scripts.events.config import BusConfig
from scripts.events.envelope import Envelope
from scripts.events.state_copy import NatsTarget
from scripts.inbox.records import Records, key_of
from tests.events import nats_server
from tests.inbox.test_records_races_nats import listing as listing

pytestmark = pytest.mark.integration

Listing = Callable[[Callable[[Any], Awaitable[object]]], None]
HELD = [f"k{number}" for number in range(7)]
AGAIN = ["new", "newer", *HELD[:-1]]


@pytest.fixture
def bus(tmp_path: Path) -> Iterator[Any]:
    with nats_server.running(tmp_path / "jetstream") as url:
        opened = nats.open_bus(BusConfig(backend="nats", url=url))
        yield opened
        opened.close()


@pytest.mark.feature("fleet-state-copy")
def test_the_state_copy_lists_every_key_that_is_written_again_and_no_deleted_one(bus: Any, listing: Listing) -> None:
    store = bus.state("hive-credentials")

    def write(keys: list[str], value: bytes) -> None:
        for key in keys:
            entry = store.get(key)
            store.update(key, value, entry.revision) if entry else store.create(key, value)

    def meanwhile() -> None:
        write(AGAIN, b"again")
        store.delete(HELD[-1], store.get(HELD[-1]).revision)

    write(HELD, b"first")
    listing(lambda _: asyncio.to_thread(meanwhile))
    target = NatsTarget(BusConfig(backend="nats", url=bus._config.url))
    try:
        assert target.entries("hive-credentials") == dict.fromkeys(AGAIN, b"again")
    finally:
        target.close()


@pytest.mark.feature("swarm-record-store")
def test_the_records_below_a_root_hold_every_one_written_again_and_no_dropped_one(
    bus: Any, listing: Listing, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A login without the right to one answer of many records lists them through a consumer."""
    records = Records(bus, "listing-proof")
    records.provision()
    monkeypatch.setattr(records, "_direct", False)

    def write(keys: list[str], value: bytes) -> None:
        for key in keys:
            records.run(lambda step, key=key: step.put(key_of("row", key), value))

    def meanwhile() -> None:
        write(AGAIN, b"again")
        records.run(lambda step: step.drop(key_of("row", HELD[-1])))

    write(HELD, b"first")
    listing(lambda _: asyncio.to_thread(meanwhile))
    found = {key: record.value for key, record in records.under("row").items()}
    assert found == {key_of("row", key): b"again" for key in AGAIN}


@pytest.mark.feature("new-swarm-inbox-over-shared-bucket")
def test_every_owner_of_the_old_inbox_is_named_while_its_messages_are_written_again(bus: Any, listing: Listing) -> None:
    store = bus.state("inbox")

    def write(swarms: list[str]) -> None:
        for swarm in swarms:
            event = Envelope(swarm, "inbox.sent", swarm, "inbox", "eng-1", 1, 0, "master", {"id": swarm}).encode()
            entry = store.get(f"send.{swarm}")
            store.update(f"send.{swarm}", event, entry.revision) if entry else store.create(f"send.{swarm}", event)

    write(HELD)
    state = bus._loop.run(bus._js.stream_info("KV_inbox")).state
    listing(lambda _: asyncio.to_thread(write, ["new", *HELD]))
    assert {*HELD} <= (bus._loop.run(legacy_inbox.owners(bus._js, state)) or set())
