import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from scripts.events import nats, nats_batch
from scripts.events.config import BusConfig
from scripts.swarm.name_state import state_key
from tests.events import nats_server

pytestmark = pytest.mark.integration
LIVE_NAMES = 50_890


@pytest.mark.feature("bus-state-batch")
def test_last_per_subject_answers_the_newest_message_of_each_held_subject(tmp_path: Path) -> None:
    with nats_server.running(tmp_path / "jetstream") as url:
        bus = nats.open_bus(BusConfig(backend="nats", url=url))
        try:
            store = bus.state("batch")
            first = store.create("a", b"one")
            second = store.update("a", b"two", first)
            store.create("b", b"three")
            subjects = ["$KV.batch.a", "$KV.batch.missing", "$KV.batch.b", "$KV.batch.a"]
            found = bus._loop.run(nats_batch.last_per_subject(bus._js, "KV_batch", subjects))
            assert sorted(found) == ["$KV.batch.a", "$KV.batch.b"]
            assert (found["$KV.batch.a"].data, found["$KV.batch.a"].seq) == (b"two", second)
            assert found["$KV.batch.b"].data == b"three"
            assert bus._loop.run(nats_batch.last_per_subject(bus._js, "KV_batch", [])) == {}
        finally:
            bus.close()


@pytest.mark.feature("bus-state-batch")
def test_a_bulk_read_of_the_live_names_store_size_answers_every_key(tmp_path: Path) -> None:
    keys = [state_key("name", f"agent-{index}") for index in range(LIVE_NAMES)]

    async def fill(js: Any) -> None:
        for start in range(0, len(keys), 2000):
            batch = keys[start : start + 2000]
            await asyncio.gather(*(js.publish(f"$KV.names.{key}", key.encode()) for key in batch))

    with nats_server.running(tmp_path / "jetstream") as url:
        bus = nats.open_bus(BusConfig(backend="nats", url=url))
        try:
            store = bus.state("names")
            store.create(keys[0], keys[0].encode())
            bus._loop.run(fill(bus._js))
            subjects = [f"$KV.names.{key}" for key in keys]
            assert len(json.dumps(subjects).encode()) > bus._nc.max_payload
            entries = store.get_many(keys)
            assert [entry.value if entry else None for entry in entries] == [key.encode() for key in keys]
        finally:
            bus.close()
