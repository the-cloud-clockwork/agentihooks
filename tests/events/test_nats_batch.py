import asyncio
import json
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from nats.errors import TimeoutError as BusTimeout

from scripts.events import nats, nats_batch
from scripts.events.config import BusConfig
from scripts.swarm.name_state import state_key
from tests.events import nats_server

pytestmark = pytest.mark.integration
LIVE_NAMES = 50_890
READS = 70
LEFT_S = 10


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


@pytest.mark.feature("bus-state-batch")
@pytest.mark.parametrize("first", ["k0", "new"], ids=["a key sent before", "a key not held before"])
@pytest.mark.parametrize("held", [40, nats_batch.WIDE + 40], ids=["by name", "by wildcard"])
def test_a_batch_read_answers_a_key_that_is_written_again_before_it_was_sent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, held: int, first: str
) -> None:
    """The bucket keeps one message of a key. Flow control stops the server about 2 MiB into the 8 MB it holds, and
    then first and the last key, which was not sent yet, are written."""
    keys, bucket = [f"k{number}" for number in range(held)], "hub-timers"
    create = nats_batch._consumer  # pyright: ignore[reportPrivateUsage]

    async def meanwhile(js: Any, stream: str, group: list[str], headers_only: bool, _: bool) -> Any:
        sub, info = await create(js, stream, group, headers_only, True)
        while sub.pending_msgs < 2:
            await asyncio.sleep(0.01)
        for key in (first, keys[-1]):
            await js.publish(f"$KV.{bucket}.{key}", b"again")
        return sub, info

    with nats_server.running(tmp_path / "jetstream") as url:
        bus = nats.open_bus(BusConfig(backend="nats", url=url))
        try:
            store = bus.state(bucket)
            for key in keys:
                store.create(key, b"x" * (8_000_000 // held))
            monkeypatch.setattr(nats_batch, "_consumer", meanwhile)
            entries = dict(zip([*keys, "new"], store.get_many([*keys, "new"])))
            assert [key for key in keys if entries[key] is None] == []
            assert [entries[key] and entries[key].value for key in (first, keys[-1])] == [b"again", b"again"]
        finally:
            bus.close()


def _readers_left(bus: Any) -> list[str]:
    """The consumers the server lists for the batch bucket, once none is left or after LEFT_S."""
    stop = time.monotonic() + LEFT_S
    while (left := bus._loop.run(bus._js.consumers_info("KV_batch"))) and time.monotonic() < stop:
        time.sleep(0.05)
    return [info.name for info in left]


@pytest.fixture
def filled(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    """A bus whose batch bucket holds two keys. The server would keep a reader that nobody removes for ten minutes."""
    monkeypatch.setattr(nats_batch, "INACTIVE_NS", 600_000_000_000)
    with nats_server.running(tmp_path / "jetstream") as url:
        bus = nats.open_bus(BusConfig(backend="nats", url=url))
        try:
            store = bus.state("batch")
            store.create("a", b"one")
            store.create("mark", b"")
            yield bus
        finally:
            bus.close()


@pytest.mark.feature("bus-state-batch")
def test_many_reads_in_a_row_leave_no_reader_on_the_server(filled: Any) -> None:
    js, a, mark = filled._js, "$KV.batch.a", "$KV.batch.mark"
    for _ in range(READS):
        assert list(filled._loop.run(nats_batch.last_per_subject(js, "KV_batch", [a]))) == [a]
        assert list(filled._loop.run(nats_batch.headers_up_to(js, "KV_batch", [a], mark))) == [a]
        page, begin = filled._loop.run(nats_batch.page_from(js, "KV_batch", "$KV.batch.>", 1, 1))
        assert (list(page), begin) == ([a], 2)
    assert _readers_left(filled) == []


@pytest.mark.feature("bus-state-batch")
def test_a_read_that_fails_or_is_cancelled_leaves_no_reader_on_the_server(
    filled: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    numbered = nats_batch._numbered  # pyright: ignore[reportPrivateUsage]

    async def endless() -> None:
        await nats_batch.headers_up_to(filled._js, "KV_batch", ["$KV.batch.a"], "$KV.batch.never")

    async def cancelled() -> int:
        reading = asyncio.Event()

        async def noted(*args: Any) -> Any:
            reading.set()
            return await numbered(*args)

        monkeypatch.setattr(nats_batch, "_numbered", noted)
        read = asyncio.ensure_future(endless())
        await reading.wait()
        made = len(await filled._js.consumers_info("KV_batch"))
        read.cancel()
        with pytest.raises(asyncio.CancelledError):
            await read
        return made

    assert filled._loop.run(cancelled()) == 1
    assert _readers_left(filled) == []
    monkeypatch.setattr(nats_batch, "TIMEOUT_S", 1.0)
    with pytest.raises(BusTimeout):
        filled._loop.run(endless())
    assert _readers_left(filled) == []
