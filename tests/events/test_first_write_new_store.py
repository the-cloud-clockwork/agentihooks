"""The first write to a store just created on several servers, by its creator or by a second process that opens it,
against real nats servers and faked answers."""

import asyncio
import secrets
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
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


@pytest.mark.timeout(240)
@pytest.mark.parametrize("held", ["none", "leader", "meta"])
def test_probe_link(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, held: str) -> None:
    import re
    import socket

    from scripts.events.lab_names import LAB_DURABLES, LAB_STREAM

    names: dict[int, bytes] = {}
    link: list[tuple[bytes, bytes]] = []
    fired: list[str] = []

    def carried(source: socket.socket, sink: socket.socket, late: str) -> None:
        try:
            while part := source.recv(1 << 16):
                if id(source) not in names and (found := re.search(rb'"server_name":"([^"]+)"', part)):
                    names[id(source)] = found[1]
                if b"RS+ " in part and (names.get(id(source)), names.get(id(sink))) in link:
                    fired.append(" ".join(one.decode()[:46] for one in re.findall(rb"RS\+ [^\r]+", part)[:3]))
                    time.sleep(2.5)
                sink.sendall(part)
        except OSError:
            pass

    monkeypatch.setattr(nats_server, "_carried", carried)
    ends: list[str] = []
    stop = time.monotonic() + 50
    turn = 0
    while time.monotonic() < stop:
        turn += 1
        link.clear()
        fired.clear()
        root = tmp_path / f"c{turn}"
        with nats_server.cluster(root, 3, late="unused") as servers:
            with _opened_bus(servers[0], replicas=3) as bus:
                time.sleep(0.5)
                infos = bus._loop.run(bus._js.consumers_info(LAB_STREAM))
                leads = {info.name: info.cluster.leader for info in infos}
            logs = [(root / f"server-{index}.log").read_text() for index in range(3)]
            meta = next(f"replicas-{i}" for i, log in enumerate(logs) if "Self is new JetStream cluster meta" in log)
            other = next((leads[name] for name, _ in LAB_DURABLES if leads[name] != meta), None)
            if other is None:
                continue
            here = next(i for i in range(3) if f"replicas-{i}" not in (meta, other))
            if held != "none":
                link.append((f"replicas-{here}".encode(), (other if held == "leader" else meta).encode()))
            began = time.monotonic()
            try:
                with _opened_bus(servers[here], replicas=3):
                    ends.append(f"ok {time.monotonic() - began:.1f} {fired[:2]}")
            except Exception as error:
                trace, lines = error.__traceback__, []
                while trace:
                    lines.append(f"{trace.tb_frame.f_code.co_name}:{trace.tb_lineno}")
                    trace = trace.tb_next
                ends.append(f"{type(error).__name__} {error} at {lines[2:4]} {fired[:3]}")
    raise AssertionError(f"PROBE link held={held} {ends}")


@pytest.mark.timeout(240)
@pytest.mark.parametrize("dropped", [False, True])
def test_probe_route(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, dropped: bool) -> None:
    import contextlib
    import re
    import socket

    names: dict[int, bytes] = {}
    system: set[int] = set()
    pairs: list[tuple[socket.socket, socket.socket]] = []

    def carried(source: socket.socket, sink: socket.socket, late: str) -> None:
        pairs.append((source, sink))
        with contextlib.suppress(OSError):
            while part := source.recv(1 << 16):
                if id(source) not in names and (found := re.search(rb'"server_name":"([^"]+)"', part)):
                    names[id(source)] = found[1]
                if b'"route_account"' in part:
                    system.update((id(source), id(sink)))
                sink.sendall(part)
        for end in (source, sink):
            with contextlib.suppress(OSError):
                end.shutdown(socket.SHUT_RDWR)

    monkeypatch.setattr(nats_server, "_carried", carried)
    ends: list[str] = []
    stop = time.monotonic() + 45
    turn = 0
    while time.monotonic() < stop:
        turn += 1
        root = tmp_path / f"c{turn}"
        with nats_server.cluster(root, 3, late="unused") as servers:
            logs = [(root / f"server-{index}.log").read_text() for index in range(3)]
            meta = next(i for i, log in enumerate(logs) if "Self is new JetStream cluster meta" in log)
            peer = (meta + 1) % 3
            with _opened_bus(servers[meta], replicas=3) as bus:
                wanted = {f"replicas-{meta}".encode(), f"replicas-{peer}".encode()}
                cut = [
                    pair
                    for pair in pairs
                    if {names.get(id(end)) for end in pair} == wanted and not system & {id(end) for end in pair}
                ]
                if dropped:
                    for end in {end for pair in cut for end in pair}:
                        with contextlib.suppress(OSError):
                            end.shutdown(socket.SHUT_RDWR)
                began = time.monotonic()
                bad: list[str] = []
                good = 0
                while time.monotonic() < began + 12:
                    name = f"S{good + len(bad)}"
                    config = StreamConfig(name=name, subjects=[name.lower()])
                    try:
                        bus._loop.run(bus._js.add_stream(config, num_replicas=3))
                        good += 1
                    except Exception as error:
                        bad.append(f"{time.monotonic() - began:.2f} {error}")
                    time.sleep(0.1)
                ends.append(f"cut {len(cut)} good {good} bad {len(bad)} {bad[:1]} {bad[-1:]}")
    raise AssertionError(f"PROBE route dropped={dropped} {ends}")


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


@pytest.mark.timeout(600)
@pytest.mark.feature("new-store-takes-its-first-write")
@pytest.mark.parametrize("opening_s", [None, 0.02], ids=["normal", "short-ask"])
def test_concurrent_new_store_opening_survives_two_thousand_leader_elections(
    tmp_path: Path, opening_s: float | None
) -> None:
    attempts, lanes = 2001, 8

    def written(bus: nats.NatsBus, name: str, key: str) -> int:
        request = bus._js._api_request

        async def asked(subject: str, req: bytes = b"", timeout: float = 5) -> dict[str, Any]:
            if opening_s is not None and (".STREAM.INFO." in subject or ".STREAM.CREATE." in subject):
                timeout = opening_s
            return await request(subject, req, timeout=timeout)

        bus._js._api_request = asked
        try:
            store = bus.state(name)
        finally:
            bus._js._api_request = request
        return store.create(key, b"x")

    def opened(one: nats.NatsBus, other: nats.NatsBus, numbers: range) -> list[str]:
        failures: list[str] = []
        with ThreadPoolExecutor(2) as both:
            for number in numbers:
                name = f"opened{number}"
                writes = [both.submit(written, bus, name, key) for bus, key in ((one, "one"), (other, "other"))]
                revisions: list[int] = []
                for write in writes:
                    try:
                        revisions.append(write.result())
                    except Exception as error:
                        failures.append(f"{number}: {type(error).__name__}: {error}")
                if revisions and len(revisions) == 2 and sorted(revisions) != [1, 2]:
                    failures.append(f"{number}: revisions {revisions}")
                one._loop.run(one._js.delete_stream(f"KV_{name}"))
        return failures

    with nats_server.cluster(tmp_path / "cluster") as servers, ExitStack() as buses, ThreadPoolExecutor(lanes) as pool:
        ones, others = (
            [buses.enter_context(_opened_bus(url, replicas=3)) for _ in range(lanes)] for url in servers[:2]
        )
        shares = [range(lane, attempts, lanes) for lane in range(lanes)]
        failures = [failure for failed in pool.map(opened, ones, others, shares) for failure in failed]
    print(f"concurrent opening: {attempts} fresh stores, {len(failures)} failures")
    assert not failures, f"{len(failures)} failures in {attempts} trials: {failures[:10]}"


@pytest.mark.timeout(600)
@pytest.mark.parametrize(
    ("attempts", "lanes", "late"), [(2001, 8, ""), (6, 1, "$KV.")], ids=["two-thousand", "late-interest"]
)
@pytest.mark.feature("new-store-takes-its-first-write")
def test_a_restricted_login_writes_first_to_new_records_stores(
    tmp_path: Path, attempts: int, lanes: int, late: str
) -> None:
    username, password = secrets.token_urlsafe(18), secrets.token_urlsafe(24)
    maker, maker_password = secrets.token_urlsafe(18), secrets.token_urlsafe(24)
    authorization = {
        "users": [
            {"user": maker, "password": maker_password},
            {
                "user": username,
                "password": password,
                "permissions": {"publish": {"allow": [">"], "deny": ["$JS.API.STREAM.CREATE.>"]}},
            },
        ]
    }

    def written(one: nats.NatsBus, other: nats.NatsBus, numbers: range) -> list[str]:
        failures: list[str] = []
        for number in numbers:
            name = f"records{number}"
            config = StreamConfig(
                name=f"KV_{name}",
                subjects=[f"$KV.{name}.>"],
                max_msgs_per_subject=1,
                discard=nats.api.DiscardPolicy.NEW,
                deny_delete=True,
                allow_atomic=True,
                allow_direct=True,
                allow_msg_ttl=True,
            )
            one._loop.run(one._js.add_stream(config, num_replicas=3))
            records = Records(other, name)
            try:
                records.run(lambda step: step.put("first", b"x"))
                assert records.get("first").value == b"x"
            except Exception as error:
                failures.append(f"{number}: {type(error).__name__}: {error}")
            one._loop.run(one._js.delete_stream(f"KV_{name}"))
        return failures

    with (
        nats_server.cluster(tmp_path / "cluster", late=late, authorization=authorization) as servers,
        ExitStack() as buses,
        ThreadPoolExecutor(lanes) as pool,
    ):
        url = servers[1].replace("://", f"://{username}:{password}@")
        creator = servers[0].replace("://", f"://{maker}:{maker_password}@")
        ones = [buses.enter_context(_opened_bus(creator)) for _ in range(lanes)]
        others = [buses.enter_context(_opened_bus(url, provision=False)) for _ in range(lanes)]
        shares = [range(lane, attempts, lanes) for lane in range(lanes)]
        failures = [failure for failed in pool.map(written, ones, others, shares) for failure in failed]
    print(f"restricted records first write: {attempts} fresh stores, {len(failures)} failures")
    assert not failures, f"{len(failures)} failures in {attempts} trials: {failures[:10]}"


@pytest.mark.parametrize("error", [NoAnswer(), APIError(code=503, description="leader unavailable")])
@pytest.mark.feature("new-store-takes-its-first-write")
def test_opening_retries_metadata_until_the_new_store_has_a_leader(
    error: Exception, monkeypatch: pytest.MonkeyPatch
) -> None:
    js, made = _created(True, False, REFUSED, age_s=0)
    kv = SimpleNamespace()
    js.stream_info = AsyncMock(side_effect=[error, made])
    js.key_value = AsyncMock(side_effect=[error, kv])
    monkeypatch.setattr(nats_replicas, "ASKED_S", 0.02)
    assert asyncio.run(nats._bound(js, "proof")) is kv
    assert js.key_value.await_count == 2


@pytest.mark.parametrize(
    "error", [NotFoundError(), APIError(code=403, description="refused")], ids=["missing", "refused"]
)
@pytest.mark.feature("new-store-takes-its-first-write")
def test_opening_a_missing_or_refused_store_does_not_wait(error: Exception, monkeypatch: pytest.MonkeyPatch) -> None:
    js: Any = SimpleNamespace(key_value=AsyncMock(side_effect=error), stream_info=AsyncMock(side_effect=error))
    sleep = AsyncMock()
    monkeypatch.setattr(nats_replicas.asyncio, "sleep", sleep)
    with pytest.raises(type(error)):
        asyncio.run(nats._bound(js, "proof"))
    assert js.key_value.await_count == 1
    assert not sleep.await_count


@pytest.mark.parametrize(
    ("refused", "ended", "asked"),
    [("KV_proof", nats_replicas.Refused, 1), ("KV_proof-other", NotFoundError, 2)],
    ids=["its-own", "another-stream"],
)
@pytest.mark.feature("new-store-takes-its-first-write")
def test_opening_ends_at_the_first_ask_the_server_refused_this_login(
    refused: str, ended: type[Exception], asked: int
) -> None:
    refusals = nats.Refusals()
    report = refusals.recording(AsyncMock())
    violation = Exception(f'nats: Permissions Violation for Publish to "$JS.API.STREAM.INFO.{refused}"')
    missing = SimpleNamespace(data=b'{"error": {"code": 404, "err_code": 10059, "description": "stream not found"}}')
    asks: list[str] = []

    async def request(subject: str, *_: Any, **__: Any) -> Any:
        asks.append(subject)
        if len(asks) > 1:
            return missing
        await report(violation)
        raise NoAnswer

    client: Any = SimpleNamespace(request=request)
    js: Any = JetStreamContext(client)
    js._api_request = refusals.ending(js._api_request)
    with pytest.raises(ended):
        asyncio.run(nats_replicas.ready(js, "KV_proof"))
    assert asks == ["$JS.API.STREAM.INFO.KV_proof"] * asked


@pytest.mark.feature("new-store-takes-its-first-write")
def test_opening_stops_retrying_at_its_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    js: Any = SimpleNamespace(
        key_value=AsyncMock(side_effect=NoAnswer()), stream_info=AsyncMock(side_effect=NoAnswer())
    )
    monkeypatch.setattr(nats_replicas, "HEARD_S", 0.02)
    monkeypatch.setattr(nats_replicas, "ASKED_S", 0.002)
    with pytest.raises(TimeoutError):
        asyncio.run(nats._bound(js, "proof"))
    assert js.key_value.await_count > 1


@pytest.mark.parametrize(
    "error", [NotFoundError(), APIError(code=403, description="refused")], ids=["missing", "refused"]
)
@pytest.mark.feature("new-store-takes-its-first-write")
def test_a_missing_or_refused_records_store_never_attempts_a_write(error: Exception) -> None:
    js = SimpleNamespace(stream_info=AsyncMock(side_effect=error))
    nc = SimpleNamespace(request=AsyncMock())
    bus = SimpleNamespace(_js=js, _nc=nc, _config=BusConfig(backend="nats", provision=False))
    records = Records(bus, "proof")
    with pytest.raises(type(error)):
        asyncio.run(records._publish([("$KV.proof.first", b"x", {})], "first"))
    assert js.stream_info.await_count == 1
    assert not nc.request.await_count


@pytest.mark.feature("new-store-takes-its-first-write")
def test_a_records_writer_waits_once_and_never_asks_again_after_warming() -> None:
    js, made = _created(True, False, NoStreamResponseError(), REFUSED, age_s=0)
    js.stream_info = AsyncMock(return_value=made)
    nc = SimpleNamespace(request=AsyncMock(return_value=SimpleNamespace(data=b'{"seq":1}')))
    bus = SimpleNamespace(_js=js, _nc=nc, _config=BusConfig(backend="nats", provision=False))
    records = Records(bus, "proof")
    messages = [("$KV.proof.first", b"x", {})]

    async def written() -> None:
        assert await records._publish(messages, "first") == 1
        asked = js.publish.await_count, js.stream_info.await_count
        assert asked == (2, 1)
        assert await records._publish(messages, "second") == 1
        assert (js.publish.await_count, js.stream_info.await_count) == asked

    asyncio.run(written())
    assert nc.request.await_count == 2
