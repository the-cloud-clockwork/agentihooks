"""The first write to a store just created on several servers, by its creator or by a second process that opens it,
against real nats servers and faked answers."""

import asyncio
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from nats.errors import TimeoutError as NoAnswer
from nats.js import JetStreamContext
from nats.js.api import StreamConfig
from nats.js.errors import APIError, NoStreamResponseError, NotFoundError

from scripts.events import envelope, nats, nats_replicas
from scripts.events.config import BusConfig, QueuePolicy
from scripts.events.nats_state import ScopedStateStore
from scripts.events.subjects import stream_name
from scripts.inbox.records import Records

from . import nats_server

pytestmark = pytest.mark.unit

Opened = tuple[str, Callable[[], Any]]


def _bucket(bus: nats.NatsBus, name: str) -> Opened:
    store = bus.state(name)
    return f"KV_{name}", lambda: store.create("first", b"x")


def _swarm_state(bus: nats.NatsBus, name: str) -> Opened:
    store = ScopedStateStore(bus, name, "inbox")
    return stream_name(name, "STATE_inbox"), lambda: store.create("first", b"x")


def _queue(bus: nats.NatsBus, name: str) -> Opened:
    queue = bus.queue(name, QueuePolicy())
    event = envelope.create(type="made", swarm="rig", entity="task", key="first", version=0, author="eng", data={})
    return nats.queue_stream(name), lambda: queue.offer(event)


def _records(bus: nats.NatsBus, name: str) -> Opened:
    records = Records(bus, name)
    records.provision(bus._config.replicas)
    return f"KV_{name}", lambda: records.run(lambda step: step.put("first", b"x"))


KINDS: dict[str, tuple[Callable[[nats.NatsBus, str], Opened], str]] = {
    "bucket": (_bucket, "$KV."),
    "swarm-state": (_swarm_state, "swarm."),
    "queue": (_queue, "agentihooks.queue."),
    "records": (_records, "$KV."),
}


def _swarm_queue(bus: nats.NatsBus, name: str) -> Opened:
    config = bus._config
    queue = nats.NatsWorkQueue(bus._loop, bus._js, f"swarm.{name}.ready.eng", QueuePolicy(), config, name)
    event = envelope.create(type="made", swarm=name, entity="task", key="first", version=0, author="eng", data={})
    return stream_name(name, "QUEUE_eng"), lambda: queue.offer(event)


SECOND: dict[str, tuple[Callable[[nats.NatsBus, str], Opened], str, bool]] = {
    **{kind: (*opened, True) for kind, opened in KINDS.items()},
    "swarm-queue": (_swarm_queue, "swarm.", True),
    "bucket-bound": (_bucket, "$KV.", False),
    "swarm-state-bound": (_swarm_state, "swarm.", False),
    "swarm-queue-bound": (_swarm_queue, "swarm.", False),
}


@contextmanager
def _opened_bus(url: str, provision: bool = True, replicas: int = 1) -> Iterator[nats.NatsBus]:
    bus = nats.open_bus(BusConfig(backend="nats", url=url, provision=provision, replicas=replicas))
    try:
        yield bus
    finally:
        bus.close()


def _written(url: str, replicas: int, kind: str, name: str) -> tuple[str, int]:
    """Open a new store, write to it once, and return the server that leads it and the messages it was ever given."""
    bus = nats.open_bus(BusConfig(backend="nats", url=url, replicas=replicas))
    try:
        stream, write = KINDS[kind][0](bus, name)
        write()
        info = bus._loop.run(bus._js.stream_info(stream))
        return info.cluster.leader, info.state.last_seq
    finally:
        bus.close()


@pytest.mark.timeout(180)
@pytest.mark.parametrize(("size", "replicas", "rounds"), [(2, 1, 3), (3, 3, 3)], ids=["one-copy", "three-copies"])
@pytest.mark.parametrize("kind", list(KINDS))
@pytest.mark.feature("new-store-takes-its-first-write")
def test_a_new_store_takes_its_first_write_though_the_connected_server_hears_late_of_it(
    tmp_path: Path, kind: str, size: int, replicas: int, rounds: int
) -> None:
    led_by_another = 0
    with nats_server.cluster(tmp_path / "cluster", size, late=KINDS[kind][1]) as servers:
        for number in range(size * rounds):
            here = number % size
            leader, stored = _written(servers[here], replicas, kind, f"new{number}")
            led_by_another += leader != f"{nats_server.CLUSTER}-{here}"
            assert stored == 1
    assert led_by_another


@pytest.mark.timeout(180)
@pytest.mark.parametrize("kind", list(SECOND))
@pytest.mark.feature("new-store-takes-its-first-write")
def test_a_second_process_writes_at_once_to_a_store_its_server_hears_late_of(tmp_path: Path, kind: str) -> None:
    opened, late, provision = SECOND[kind]
    led_by_another = 0
    with nats_server.cluster(tmp_path / "cluster", 2, late=late) as servers:
        for here in range(2):
            with _opened_bus(servers[1 - here]) as first, _opened_bus(servers[here], provision) as second:
                stream, _ = opened(first, f"new{here}")
                _, write = opened(second, f"new{here}")
                write()
                info = first._loop.run(first._js.stream_info(stream))
            led_by_another += info.cluster.leader != f"{nats_server.CLUSTER}-{here}"
            assert info.state.last_seq == 1
    assert led_by_another


@pytest.mark.timeout(120)
@pytest.mark.feature("new-store-takes-its-first-write")
def test_two_processes_that_open_a_store_of_three_copies_at_once_both_write_to_it(tmp_path: Path) -> None:
    def written(bus: nats.NatsBus, name: str, key: str) -> int:
        return bus.state(name).create(key, b"x")

    with (
        nats_server.cluster(tmp_path / "cluster") as servers,
        _opened_bus(servers[0], replicas=3) as one,
        _opened_bus(servers[1], replicas=3) as other,
        ThreadPoolExecutor(2) as both,
    ):
        for number in range(10):
            name = f"new{number}"
            writes = [both.submit(written, bus, name, key) for bus, key in ((one, "one"), (other, "other"))]
            assert sorted(write.result() for write in writes) == [1, 2]


@pytest.mark.timeout(120)
@pytest.mark.feature("new-store-takes-its-first-write")
def test_a_store_that_exists_for_a_while_opens_without_a_write(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[str] = []
    publish = JetStreamContext.publish

    async def counted(self: JetStreamContext, subject: str, *args: Any, **kwargs: Any) -> Any:
        sent.append(subject)
        return await publish(self, subject, *args, **kwargs)

    def opened() -> None:
        bus = nats.open_bus(BusConfig(backend="nats", url=servers[0]))
        try:
            for kind, (made, _) in KINDS.items():
                made(bus, f"kept-{kind}")
        finally:
            bus.close()

    monkeypatch.setattr(JetStreamContext, "publish", counted)
    with nats_server.cluster(tmp_path / "cluster", 2) as servers:
        opened()
        asked = len(sent)
        monkeypatch.setattr(nats_replicas, "HEARD_S", 0.1)
        time.sleep(0.2)
        opened()
    assert asked >= len(KINDS)
    assert len(sent) == asked


def _created(clustered: bool, did_create: bool, *answers: object, age_s: float = 3600) -> tuple[Any, Any]:
    """A faked server that answers a create, and the writes after it in their order, the last one again and again."""
    left = [*answers]

    async def publish(*_: Any, **__: Any) -> Any:
        answer = left.pop(0) if len(left) > 1 else left[0]
        if isinstance(answer, Exception):
            raise answer
        return answer

    made = SimpleNamespace(
        did_create=did_create,
        created=datetime.now(UTC) - timedelta(seconds=age_s),
        cluster=SimpleNamespace(leader="other") if clustered else None,
        config=StreamConfig(name="S", subjects=["a.*.b", "s.>"]),
    )
    js: Any = SimpleNamespace(add_stream=AsyncMock(return_value=made), publish=AsyncMock(side_effect=publish))
    return js, made


REFUSED = APIError(code=400, err_code=10060, description="expected stream does not match")


@pytest.mark.parametrize(
    ("clustered", "did_create", "answers", "asked"),
    [
        (True, True, [REFUSED], 1),
        (True, True, [NoStreamResponseError(), NoStreamResponseError(), REFUSED], 3),
        (True, True, [NoAnswer()], 1),
        (True, True, [NoStreamResponseError(), NoAnswer()], 2),
        (True, False, [REFUSED], 0),
        (False, True, [REFUSED], 0),
    ],
    ids=["heard", "heard-late", "login-may-not-write", "late-and-no-answer", "exists", "one-server"],
)
@pytest.mark.feature("new-store-takes-its-first-write")
def test_a_create_asks_until_a_new_store_is_heard_of_and_no_longer(
    clustered: bool, did_create: bool, answers: list[Exception], asked: int
) -> None:
    js, made = _created(clustered, did_create, *answers)
    assert asyncio.run(nats_replicas.create(js, 1, "S", StreamConfig(subjects=["a.*.b", "s.>"]))) is made
    assert js.publish.await_count == asked
    assert {one.args for one in js.publish.await_args_list} <= {("s._check.heard", b"")}


@pytest.mark.parametrize(("age_s", "asked"), [(0.0, 3), (-5.0, 3), (3600.0, 0)], ids=["now", "clock-ahead", "older"])
@pytest.mark.feature("new-store-takes-its-first-write")
def test_a_store_another_process_made_is_asked_for_only_while_it_is_new(age_s: float, asked: int) -> None:
    js, made = _created(True, False, NoStreamResponseError(), NoStreamResponseError(), REFUSED, age_s=age_s)
    assert asyncio.run(nats_replicas.create(js, 1, "S", StreamConfig(subjects=["s.>"]))) is made
    assert js.publish.await_count == asked


@pytest.mark.parametrize("opened", [_swarm_state, _swarm_queue], ids=["swarm-state", "swarm-queue"])
@pytest.mark.feature("new-store-takes-its-first-write")
def test_a_store_that_appears_while_a_login_that_makes_none_looks_for_it_is_asked_for(
    monkeypatch: pytest.MonkeyPatch, opened: Callable[[Any, str], Opened]
) -> None:
    js, made = _created(True, False, NoStreamResponseError(), REFUSED, age_s=0)
    made.config.metadata = None
    js.stream_info = AsyncMock(side_effect=[NotFoundError(), NotFoundError(), made])
    monkeypatch.setattr(nats, "_pull", AsyncMock(return_value=(None, None)))
    bus: Any = SimpleNamespace(
        _js=js, _loop=SimpleNamespace(run=asyncio.run), _config=BusConfig(backend="nats", provision=False)
    )
    opened(bus, "rig")
    assert js.publish.await_count == 2


@pytest.mark.feature("new-store-takes-its-first-write")
def test_a_store_nobody_listens_for_is_still_opened_after_a_while(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(nats_replicas, "HEARD_S", 0.1, raising=False)
    js, made = _created(True, True, NoStreamResponseError())
    assert asyncio.run(nats_replicas.create(js, 1, "S", StreamConfig(subjects=["s.>"]))) is made
    assert js.publish.await_count > 1
