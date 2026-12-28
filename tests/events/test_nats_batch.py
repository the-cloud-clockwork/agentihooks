import asyncio
import json
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from nats.errors import TimeoutError as BusTimeout

from scripts.events import nats, nats_batch, nkey
from scripts.events.config import BusConfig
from scripts.swarm.name_state import state_key
from tests.events import nats_server

pytestmark = pytest.mark.integration
LIVE_NAMES = 50_890
READS = 70
LEFT_S = 10
END, AGAIN = "the end", "asked again"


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

    async def meanwhile(js: Any, stream: str, group: list[str], headers_only: bool, *_: Any) -> Any:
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
            read = {entry.key: entry.value for entry in store.get_many([*keys, "new"]) if entry}
            assert [key for key in keys if key not in read] == []
            assert (read[first], read[keys[-1]]) == (b"again", b"again")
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


@pytest.mark.feature("bus-backup-off-workstation")
def test_one_reader_gives_every_message_of_a_stream_in_order_and_is_gone_after(filled: Any) -> None:
    filled._loop.run(filled._js.publish("$KV.batch.a", b"two", headers={"kept": "yes"}))

    async def read(begin: int) -> list[tuple[int, str, bytes, dict[str, str]]]:
        return [
            (msg.metadata.sequence.stream, msg.subject, msg.data, dict(msg.headers or {}))
            async for msg in nats_batch.messages_from(filled._js, "KV_batch", begin)
        ]

    last = (3, "$KV.batch.a", b"two", {"kept": "yes"})
    found = filled._loop.run(read(1))
    assert [(seq, subject, data) for seq, subject, data, _ in found] == [
        (1, "$KV.batch.a", b"one"),
        (2, "$KV.batch.mark", b""),
        last[:3],
    ]
    assert filled._loop.run(read(3)) == [last]
    assert filled._loop.run(read(4)) == []
    assert _readers_left(filled) == []


async def _sequences(js: Any, stream: str) -> list[int]:
    return [msg.metadata.sequence.stream async for msg in nats_batch.messages_from(js, stream, 1)]


@pytest.mark.feature("bus-backup-off-workstation")
@pytest.mark.parametrize("held_back_s", [0, 1], ids=["at once", "after some heartbeats"])
def test_a_reader_gives_every_message_when_the_first_ones_of_the_stream_are_gone(
    filled: Any, monkeypatch: pytest.MonkeyPatch, held_back_s: int
) -> None:
    """The server starts at the third message, so a heartbeat before it names 2. It sends one while it is paused."""
    body = nats_batch._body  # pyright: ignore[reportPrivateUsage]

    def paused(*args: Any, **more: Any) -> bytes:
        asked = json.loads(body(*args, **more))
        until = datetime.now(UTC) + timedelta(seconds=held_back_s)
        return json.dumps({**asked, "config": {**asked["config"], "pause_until": until.isoformat()}}).encode()

    for value in (b"three", b"four"):
        filled._loop.run(filled._js.publish("$KV.batch.c", value))
    filled._loop.run(filled._js.purge_stream("KV_batch", seq=3))
    if held_back_s:
        monkeypatch.setattr(nats_batch, "_body", paused)
    held = filled._loop.run(filled._js.stream_info("KV_batch")).state
    assert filled._loop.run(_sequences(filled._js, "KV_batch")) == [*range(held.first_seq, held.last_seq + 1)]
    assert held.first_seq > 1


def _one_goes_unsent(js: Any, monkeypatch: pytest.MonkeyPatch, gone: int) -> list[str]:
    """Flow control stops the server about 2 MiB into the 7 MB it holds, and then one it did not send yet goes. The list
    takes END once a heartbeat tells the read that the server is past all the stream holds, and AGAIN for each message
    the read waits for after that."""
    create = nats_batch._consumer  # pyright: ignore[reportPrivateUsage]
    waits: list[str] = []

    async def meanwhile(*args: Any) -> Any:
        sub, info = await create(*args)
        held = (await js.stream_info("BIG")).state.last_seq
        take = sub.next_msg

        async def taken(timeout: float | None = 1.0) -> Any:
            if waits:
                waits.append(AGAIN)
            msg = await take(timeout)
            headers = msg.headers or {}
            asks = msg.reply or headers.get(nats_batch.STALLED)
            if not waits and not asks and int(headers.get(nats_batch.PASSED, 0)) >= held:
                waits.append(END)
            return msg

        monkeypatch.setattr(sub, "next_msg", taken)
        async with asyncio.timeout(LEFT_S):
            while sub.pending_msgs < 2:
                await asyncio.sleep(0.01)
        await js.delete_msg("BIG", gone)
        return sub, info

    monkeypatch.setattr(nats_batch, "_consumer", meanwhile)
    return waits


@pytest.mark.feature("bus-backup-off-workstation")
@pytest.mark.parametrize("gone", [7, 8], ids=["last but one", "last"])
def test_a_read_does_not_wait_for_a_message_that_went_before_it_was_sent(
    filled: Any, monkeypatch: pytest.MonkeyPatch, gone: int
) -> None:
    js = filled._js
    filled._loop.run(js.add_stream(name="BIG", subjects=["big.>"]))
    for number in range(8):
        filled._loop.run(js.publish(f"big.{number}", b"x" * 900_000))
    waits = _one_goes_unsent(js, monkeypatch, gone)
    assert filled._loop.run(_sequences(js, "BIG")) == [seq for seq in range(1, 9) if seq != gone]
    assert waits == [END]


@pytest.mark.feature("bus-state-batch")
@pytest.mark.parametrize("others", [0, 1], ids=["alone", "another subject last"])
@pytest.mark.parametrize("gone", [5, 7, 8], ids=["in the middle", "last but one", "last"])
def test_a_listing_does_not_wait_for_a_message_that_went_before_it_was_sent(
    filled: Any, monkeypatch: pytest.MonkeyPatch, gone: int, others: int
) -> None:
    js, names = filled._js, [f"big.{number}" for number in range(1, 9)]
    filled._loop.run(js.add_stream(name="BIG", subjects=["big.>", "other"]))
    for name in names:
        filled._loop.run(js.publish(name, b"x" * 900_000))
    for _ in range(others):
        filled._loop.run(js.publish("other", b""))
    waits = _one_goes_unsent(js, monkeypatch, gone)
    found = filled._loop.run(nats_batch.last_per_subject(js, "BIG", ["big.*"], paced=True))
    assert list(found) == [name for name in names if name != f"big.{gone}"]
    assert waits == [END]


@pytest.mark.feature("bus-backup-off-workstation")
@pytest.mark.parametrize(
    ("allow", "may"),
    [
        (["$JS.API.CONSUMER.CREATE.S", "$JS.FC.S.>"], True),
        (["$JS.API.CONSUMER.CREATE.S"], False),
        (["$JS.FC.S.>"], False),
        (["$JS.API.CONSUMER.CREATE.OTHER", "$JS.FC.OTHER.>"], False),
    ],
    ids=["both", "no pacing", "no reader", "another stream"],
)
def test_a_login_may_read_a_whole_stream_only_with_both_rights_on_it(allow: list[str], may: bool) -> None:
    jwt = nkey.encode_jwt(nkey.create(nkey.ACCOUNT), "U", "reader", {"pub": {"allow": allow}})
    bound: Any = SimpleNamespace(_nc=SimpleNamespace(_user_jwt_cb=jwt.encode), _prefix="$JS.API")
    unbound: Any = SimpleNamespace(_nc=SimpleNamespace(), _prefix="$JS.API")
    assert nats_batch.may_stream(bound, "S") is may
    assert nats_batch.may_stream(unbound, "S")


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
