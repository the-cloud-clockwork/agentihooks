import asyncio
import base64
import random
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, cast

import pytest

from scripts.ci_lab import scheduler
from scripts.ci_lab.webhooks import HeadEvent, envelope
from scripts.events import nats
from scripts.events.config import BusConfig, QueuePolicy
from tests.events import nats_server

pytestmark = pytest.mark.unit

SETTLE_MS = 10_000


@pytest.mark.feature("lab-head-undecodable-dead-letter")
@pytest.mark.parametrize(
    "payload",
    [b"{", b"\xff", b"[]", b"{}", b"[" * 10000 + b"]" * 10000, b"", b"full-limit"],
    ids=["json", "utf8", "array", "fields", "depth", "near-limit", "full-limit"],
)
def test_an_undecodable_head_is_dead_lettered_and_the_next_head_is_read(payload: bytes, tmp_path: Path) -> None:
    policy = QueuePolicy(max_deliver=1)
    good = HeadEvent("push", "https://github.com/o/r", "a" * 40, "b" * 40, "dev", "pushed")
    with nats_server.running(tmp_path / "jetstream") as url:
        bus = nats.open_bus(BusConfig(url=url, queue=policy))
        try:
            if not payload:
                payload = b"\xff" * (bus._nc.max_payload * 9 // 10)
            elif payload == b"full-limit":
                payload = b"\xff" + random.Random(0).randbytes(bus._nc.max_payload - 1)
            consumer = bus.lab_heads.consumer(scheduler.DURABLE, scheduler.SUBJECT)
            inbox = scheduler.BusInbox(cast(scheduler.Consumer, consumer), batch=2, timeout_ms=100)
            published = bus._loop.run(bus._js.publish("ci.lab.head.push", payload))
            assert published.stream == nats.LAB_STREAM
            bus.lab_heads.publish("ci.lab.head.push", envelope(good))
            errors = []
            heads = []
            until = time.monotonic() + SETTLE_MS / 1000
            while True:
                try:
                    heads.extend(inbox.heads())
                    inbox.confirm()
                except (ValueError, RecursionError, nats.nats_payload.PayloadTooLarge) as error:
                    errors.append(type(error).__name__)
                info = bus._loop.run(bus._js.consumer_info(nats.LAB_STREAM, nats.consumer_name(scheduler.DURABLE)))
                if errors or (heads and info.num_ack_pending == 0) or time.monotonic() > until:
                    break
            bus._loop.run(bus._js.purge_stream(nats.LAB_STREAM))
            reader = bus.dead.consumer("malformed-proof", "dead.>")
            letters = reader.fetch(1, SETTLE_MS)
            print(
                f"decode_errors={errors} redelivered={info.num_redelivered} "
                f"pending={info.num_ack_pending} dead_letters={len(letters)}"
            )
            assert not errors, f"undecodable lab head was redelivered: {errors}; pending={info.num_ack_pending}"
            assert [head.event for head in heads] == [good]
            assert info.num_ack_pending == 0
            assert info.num_pending == 0
            assert info.delivered.consumer_seq == 2, "a head was delivered more than once"
            assert len(letters) == 1
            read = bus._loop.run(bus._js.consumer_info(nats.DEAD_STREAM, nats.consumer_name("malformed-proof")))
            assert read.num_pending == 0, "more than one head was dead lettered"
            letter = letters[0].event
            assert letter.type == "dead_lettered"
            assert letter.data["source"] == f"events.{scheduler.DURABLE}"
            assert letter.data["attempts"] == 1
            original = letter.data["event"]
            assert original["id"] == f"{nats.LAB_STREAM}:{published.seq}"
            assert letter.cause == original["id"]
            assert original["type"] == "undecodable"
            assert original["swarm"] == "unknown"
            assert original["entity"] == "message"
            assert original["key"] == "ci.lab.head.push"
            assert original["version"] == 0
            assert original["time"] == 0
            assert original["author"] == "events"
            assert original["data"]["subject"] == "ci.lab.head.push"
            assert base64.b64decode(original["data"]["payload"], validate=True) == payload
            letters[0].ack()
            assert inbox.heads() == []
            assert reader.fetch(1, 100) == []
        finally:
            bus.close()


@pytest.mark.feature("lab-head-undecodable-dead-letter")
def test_an_undecodable_head_stays_pending_when_dead_letter_publication_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def refuse(*args: object, **kwargs: object) -> None:
        raise OSError("dead stream unavailable")

    with nats_server.running(tmp_path / "jetstream") as url:
        bus = nats.open_bus(BusConfig(url=url, queue=QueuePolicy(max_deliver=1, ack_wait_ms=20)))
        try:
            consumer = bus.lab_heads.consumer(scheduler.DURABLE, scheduler.SUBJECT)
            bus._loop.run(bus._js.publish("ci.lab.head.push", b"{", stream=nats.LAB_STREAM))
            with monkeypatch.context() as patch:
                patch.setattr(nats.nats_payload, "publish", refuse)
                with pytest.raises(OSError, match="^dead stream unavailable$"):
                    consumer.fetch(1, 100)
            info = bus._loop.run(bus._js.consumer_info(nats.LAB_STREAM, nats.consumer_name(scheduler.DURABLE)))
            assert info.num_ack_pending == 1
            assert bus._loop.run(bus._js.stream_info(nats.DEAD_STREAM)).state.messages == 0
            time.sleep(0.04)
            assert consumer.fetch(1, 100) == []
            info = bus._loop.run(bus._js.consumer_info(nats.LAB_STREAM, nats.consumer_name(scheduler.DURABLE)))
            assert info.num_ack_pending == 0
            reader = bus.dead.consumer("publish-refused-proof", "dead.>")
            letters = reader.fetch(2, 100)
            assert len(letters) == 1
            assert base64.b64decode(letters[0].event.data["event"]["data"]["payload"], validate=True) == b"{"
            letters[0].ack()
        finally:
            bus.close()


@pytest.mark.feature("lab-head-undecodable-dead-letter")
def test_an_undecodable_head_has_one_retained_letter_when_termination_is_lost(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def refuse(message: nats.Msg) -> None:
        assert message.data == b"\xff"
        raise OSError("termination lost")

    with nats_server.running(tmp_path / "jetstream") as url:
        bus = nats.open_bus(BusConfig(url=url, queue=QueuePolicy(max_deliver=1, ack_wait_ms=20), dedupe_window_ms=100))
        try:
            consumer = bus.lab_heads.consumer(scheduler.DURABLE, scheduler.SUBJECT)
            published = bus._loop.run(bus._js.publish("ci.lab.head.push", b"\xff", stream=nats.LAB_STREAM))
            with monkeypatch.context() as patch:
                patch.setattr(nats, "_term", refuse)
                with pytest.raises(OSError, match="^termination lost$"):
                    consumer.fetch(1, 100)
            info = bus._loop.run(bus._js.consumer_info(nats.LAB_STREAM, nats.consumer_name(scheduler.DURABLE)))
            assert info.num_ack_pending == 1
            assert bus._loop.run(bus._js.stream_info(nats.DEAD_STREAM)).state.messages == 1
            time.sleep(0.15)
            assert consumer.fetch(1, 100) == []
            info = bus._loop.run(bus._js.consumer_info(nats.LAB_STREAM, nats.consumer_name(scheduler.DURABLE)))
            assert info.num_ack_pending == 0
            assert info.num_pending == 0
            reader = bus.dead.consumer("term-lost-proof", "dead.>")
            letters = reader.fetch(2, 100)
            assert len(letters) == 1
            letter = letters[0].event
            assert letter.cause == f"{nats.LAB_STREAM}:{published.seq}"
            assert letter.data["attempts"] == 1
            assert base64.b64decode(letter.data["event"]["data"]["payload"], validate=True) == b"\xff"
            letters[0].ack()
            assert reader.fetch(1, 100) == []
        finally:
            bus.close()


@contextmanager
def _held(bus: nats.NatsBus, prefix: bytes, seconds: float) -> Iterator[None]:
    original = bus._nc.publish
    late: list[asyncio.Task[None]] = []

    async def publish(subject: str, payload: bytes = b"", reply: str = "", headers: Any = None) -> None:
        if not payload.startswith(prefix):
            await original(subject, payload, reply=reply, headers=headers)
            return

        async def send() -> None:
            await asyncio.sleep(seconds)
            await original(subject, payload, reply=reply, headers=headers)

        late.append(asyncio.get_running_loop().create_task(send()))

    bus._nc.publish = publish
    try:
        yield
    finally:
        bus._nc.publish = original
        if late:
            bus._loop.run(asyncio.wait(late))


@pytest.mark.feature("nats-consumer-confirmed-termination")
def test_an_undecodable_head_is_no_longer_pending_once_fetch_returns_while_its_termination_is_slow(
    tmp_path: Path,
) -> None:
    with nats_server.running(tmp_path / "jetstream") as url:
        bus = nats.open_bus(BusConfig(url=url, queue=QueuePolicy(max_deliver=1, ack_wait_ms=5_000)))
        try:
            consumer = bus.lab_heads.consumer(scheduler.DURABLE, scheduler.SUBJECT)
            bus._loop.run(bus._js.publish("ci.lab.head.push", b"\xff", stream=nats.LAB_STREAM))
            with _held(bus, b"+TERM", 0.2):
                assert consumer.fetch(1, 100) == []
                info = bus._loop.run(bus._js.consumer_info(nats.LAB_STREAM, nats.consumer_name(scheduler.DURABLE)))
            assert (info.num_ack_pending, info.num_redelivered, info.num_pending) == (0, 0, 0)
            letters = bus.dead.consumer("slow-term-proof", "dead.>").fetch(2, 100)
            assert len(letters) == 1
            letters[0].ack()
        finally:
            bus.close()
