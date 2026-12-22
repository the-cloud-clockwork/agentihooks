"""Replica counts of the bus's JetStream streams and buckets, on a three server cluster and against a faked server."""

import asyncio
import time
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock, call

import nats as nats_py
import pytest
from nats.js import JetStreamContext
from nats.js.api import StreamConfig, StreamInfo, StreamsListIterator
from nats.js.errors import APIError

from scripts.events import nats, nats_replicas
from scripts.events.config import REPLICAS_ENV, SCOPED_STATE_BUCKETS, BusConfig, QueuePolicy
from scripts.events.subjects import STOPS, stream_name

from . import nats_server

pytestmark = pytest.mark.unit

REPLICAS = "AGENTIHOOKS_BUS_REPLICAS"
COUNT = 3
POLICY = QueuePolicy(max_deliver=2, ack_wait_ms=1000)
SWARM = "replicas"
ORPHAN = "ORPHAN"
QUEUES = 2


@pytest.fixture(scope="module")
def servers(tmp_path_factory: pytest.TempPathFactory) -> Iterator[list[str]]:
    with nats_server.cluster(tmp_path_factory.mktemp("cluster")) as urls:
        yield urls


@pytest.fixture
def url(servers: list[str]) -> str:
    asyncio.run(_wipe(servers[0]))
    return servers[0]


async def _listed(js: JetStreamContext, deadline_s: float = 10) -> list[StreamInfo]:
    """Return every stream once a listing names them all, because a stream electing its leader after a replica change
    is missing from the listing for a moment."""
    stop = time.monotonic() + deadline_s
    while True:
        page = await js.streams_info_iterator()
        assert isinstance(page, StreamsListIterator)
        streams = list(page)
        if len(streams) == page.total or time.monotonic() >= stop:
            return streams
        await asyncio.sleep(0.1)


async def _wipe(url: str) -> None:
    client = await nats_py.connect(url)
    try:
        js = client.jetstream()
        for info in await _listed(js):
            assert info.config.name
            await js.delete_stream(info.config.name)
    finally:
        await client.close()


async def _read(url: str) -> dict[str | None, tuple[int | None, int]]:
    client = await nats_py.connect(url)
    try:
        return {
            info.config.name: (info.config.num_replicas, info.state.messages)
            for info in await _listed(client.jetstream())
        }
    finally:
        await client.close()


async def _write(url: str) -> None:
    client = await nats_py.connect(url)
    try:
        js = client.jetstream()
        await js.add_stream(name=ORPHAN, subjects=[f"{ORPHAN.lower()}.>"])
        await js.publish(f"{ORPHAN.lower()}.kept", b"kept")
        await (await js.key_value("hub-github")).put("pull", b"open")
    finally:
        await client.close()


def _bus(url: str, replicas: int, scoped: bool) -> nats.NatsBus:
    environ = {"AGENTIHOOKS_BUS_URL": url, REPLICAS: str(replicas), "AGENTIHOOKS_BUS_SCOPED": "1" if scoped else "0"}
    return nats.open_bus(BusConfig.from_environ(environ))


def _provision(url: str, replicas: int) -> None:
    scoped = _bus(url, replicas, scoped=True)
    try:
        scoped.state("hub-github")
        scoped.state("hub-timers")
        scoped.for_swarm(SWARM).queue("eng", POLICY)
    finally:
        scoped.close()
    root = _bus(url, replicas, scoped=False)
    try:
        root.queue("work", POLICY)
    finally:
        root.close()


@pytest.mark.feature("swarm-streams-hold-the-bus-replica-count")
def test_a_replicated_bus_creates_every_stream_and_bucket_at_its_replica_count(url: str) -> None:
    _provision(url, COUNT)
    held = asyncio.run(_read(url))
    expected = {
        nats.EVENT_STREAM,
        nats.DEAD_STREAM,
        nats.LAB_STREAM,
        "KV_hub-github",
        "KV_hub-timers",
        stream_name(SWARM, "EVENTS"),
        stream_name(SWARM, "DEAD"),
        stream_name(SWARM, STOPS),
        *(stream_name(SWARM, f"STATE_{bucket}") for bucket in SCOPED_STATE_BUCKETS),
    }
    assert expected <= set(held)
    assert len(held) == len(expected) + QUEUES
    assert {replicas for replicas, _ in held.values()} == {COUNT}


@pytest.mark.feature("swarm-streams-hold-the-bus-replica-count")
def test_existing_single_replica_streams_and_buckets_are_raised_in_place_keeping_their_messages(url: str) -> None:
    _provision(url, 1)
    asyncio.run(_write(url))
    before = asyncio.run(_read(url))
    assert {replicas for replicas, _ in before.values()} == {1}
    assert before[ORPHAN][1] == before["KV_hub-github"][1] == 1
    _provision(url, COUNT)
    assert asyncio.run(_read(url)) == {name: (COUNT, messages) for name, (_, messages) in before.items()}


@pytest.mark.feature("swarm-streams-hold-the-bus-replica-count")
def test_a_bus_at_the_default_count_keeps_replicated_streams_at_their_count(url: str) -> None:
    _provision(url, COUNT)
    _provision(url, 1)
    assert {replicas for replicas, _ in asyncio.run(_read(url)).values()} == {COUNT}


@pytest.mark.feature("swarm-streams-hold-the-bus-replica-count")
def test_the_replica_count_defaults_to_one_and_comes_from_the_environment() -> None:
    assert BusConfig().replicas == BusConfig.from_environ({}).replicas == 1
    assert REPLICAS_ENV == REPLICAS
    assert BusConfig.from_environ({REPLICAS: "3"}).replicas == COUNT


@pytest.mark.parametrize("count", [0, -3, True, 2.0, "3"])
def test_a_replica_count_that_is_not_a_positive_whole_number_is_refused(count: object) -> None:
    with pytest.raises(ValueError, match="^bus replicas must be a positive integer$"):
        BusConfig(replicas=count)  # pyright: ignore[reportArgumentType]


def test_a_replica_count_setting_that_is_not_a_number_is_refused() -> None:
    with pytest.raises(ValueError):
        BusConfig.from_environ({REPLICAS: "three"})


def _info(name: str, held: int | None) -> SimpleNamespace:
    return SimpleNamespace(config=StreamConfig(name=name, subjects=[name.lower()], num_replicas=held))


def _faked(held: int | None, *created: object) -> Any:
    return SimpleNamespace(
        add_stream=AsyncMock(side_effect=created),
        stream_info=AsyncMock(return_value=_info("S", held)),
        update_stream=AsyncMock(side_effect=lambda config: SimpleNamespace(config=config)),
    )


def _wanted(held: int) -> Any:
    return call(StreamConfig(subjects=["s"]), name="S", num_replicas=held)


def test_a_create_meeting_a_stream_with_fewer_replicas_raises_it_and_creates_at_the_count() -> None:
    js = _faked(None, APIError(err_code=nats_replicas.NAME_IN_USE), "created")
    assert asyncio.run(nats_replicas.create(js, 2, "S", StreamConfig(subjects=["s"]))) == "created"
    js.stream_info.assert_awaited_once_with("S")
    [update] = js.update_stream.await_args_list
    assert update.kwargs["config"].num_replicas == 2
    assert update.kwargs["config"].subjects == ["s"]
    assert js.add_stream.await_args_list == [_wanted(2)] * 2


def test_a_create_meeting_a_stream_with_more_replicas_keeps_its_count() -> None:
    js = _faked(COUNT, APIError(err_code=nats_replicas.NAME_IN_USE), "kept")
    assert asyncio.run(nats_replicas.create(js, 1, "S", StreamConfig(subjects=["s"]))) == "kept"
    js.update_stream.assert_not_awaited()
    assert js.add_stream.await_args_list == [_wanted(1), _wanted(COUNT)]


def test_a_create_meeting_a_stream_at_the_same_count_raises_its_other_difference() -> None:
    js = _faked(2, APIError(err_code=nats_replicas.NAME_IN_USE))
    with pytest.raises(APIError) as caught:
        asyncio.run(nats_replicas.create(js, 2, "S", StreamConfig(subjects=["s"])))
    assert caught.value.err_code == nats_replicas.NAME_IN_USE
    js.update_stream.assert_not_awaited()
    js.add_stream.assert_awaited_once()


def test_a_create_failing_for_another_reason_raises_without_reading_the_stream() -> None:
    js = _faked(1, APIError(err_code=10059))
    with pytest.raises(APIError) as caught:
        asyncio.run(nats_replicas.create(js, COUNT, "S", StreamConfig(subjects=["s"])))
    assert caught.value.err_code == 10059
    js.stream_info.assert_not_awaited()


def test_raise_all_raises_each_stream_below_the_count_across_every_page() -> None:
    low, high = _info("LOW", 1), _info("HIGH", COUNT)
    js: Any = SimpleNamespace(
        streams_info=AsyncMock(side_effect=[[low], [high], []]),
        update_stream=AsyncMock(side_effect=lambda config: SimpleNamespace(config=config)),
    )
    asyncio.run(nats_replicas.raise_all(js, COUNT))
    assert js.streams_info.await_args_list == [call(offset=0), call(offset=1), call(offset=2)]
    [update] = js.update_stream.await_args_list
    assert (update.kwargs["config"].name, update.kwargs["config"].num_replicas) == ("LOW", COUNT)


def _faked_bus(monkeypatch: pytest.MonkeyPatch, config: BusConfig) -> tuple[nats.NatsBus, Any]:
    """Return a bus opened on a faked server holding no stream, with that server's JetStream."""
    js: Any = SimpleNamespace(
        stream_info=AsyncMock(side_effect=nats.NotFoundError()),
        streams_info=AsyncMock(return_value=[]),
        add_stream=AsyncMock(),
        add_consumer=AsyncMock(),
        create_key_value=AsyncMock(),
        key_value=AsyncMock(),
    )
    client = SimpleNamespace(jetstream=Mock(return_value=js), close=AsyncMock(), options={})
    monkeypatch.setattr(nats.nats_client, "connect", AsyncMock(return_value=client))
    return nats.NatsBus(config, "nats://localhost:4222"), js


@pytest.mark.parametrize(("count", "listings"), [(1, 1), (2, 2)])
def test_a_provisioning_bus_lists_the_account_for_its_seal_and_again_above_one_replica(
    monkeypatch: pytest.MonkeyPatch, count: int, listings: int
) -> None:
    bus, js = _faked_bus(monkeypatch, BusConfig(replicas=count))
    try:
        assert js.streams_info.await_count == listings
    finally:
        bus.close()


def test_a_provisioning_bus_creates_its_streams_and_buckets_at_its_count(monkeypatch: pytest.MonkeyPatch) -> None:
    bus, js = _faked_bus(monkeypatch, BusConfig(replicas=COUNT))
    try:
        bus.state("hub-github")
        made = js.add_stream.await_args_list
        names = [one.kwargs.get("name") or one.args[0].name for one in made]
        assert names == [nats.EVENT_STREAM, nats.DEAD_STREAM, nats.LAB_STREAM, "KV_hub-github"]
        assert [one.kwargs["num_replicas"] for one in made] == [COUNT] * 4
    finally:
        bus.close()


def test_a_state_store_provisions_its_bucket_at_one_replica_unless_given_a_count() -> None:
    js: Any = SimpleNamespace(add_stream=AsyncMock(), key_value=AsyncMock())
    loop: Any = SimpleNamespace(run=asyncio.run)
    nats.NatsStateStore(loop, js, "hub-github", True)
    nats.NatsStateStore(loop, js, "hub-github", True, COUNT)
    assert [made.kwargs["num_replicas"] for made in js.add_stream.await_args_list] == [1, COUNT]


def test_provisioning_raises_a_bucket_outside_the_state_limits_that_holds_fewer_replicas() -> None:
    held = _info("KV_hub-github", 1)
    held.config.max_msgs_per_subject = nats.KV_HISTORY
    js: Any = SimpleNamespace(
        add_stream=AsyncMock(side_effect=APIError(err_code=nats_replicas.NAME_IN_USE)),
        key_value=AsyncMock(return_value="raised"),
        stream_info=AsyncMock(return_value=held),
        update_stream=AsyncMock(side_effect=lambda config: SimpleNamespace(config=config)),
    )
    assert asyncio.run(nats.provision_state(js, "hub-github", COUNT)) == "raised"
    js.stream_info.assert_awaited_once_with("KV_hub-github")
    [update] = js.update_stream.await_args_list
    assert (update.kwargs["config"].name, update.kwargs["config"].num_replicas) == ("KV_hub-github", COUNT)
    js.add_stream.assert_awaited_once()


import json
import os
import shutil
import signal
import subprocess
import warnings
from collections import Counter
from dataclasses import replace
from pathlib import Path

from nats.errors import Error as NatsError

from hooks.memory import archive
from scripts.swarm_v2 import backup, backup_jetstream

LOADED = 24
FILLED = 3000
COUNTER = "KV_counter"
RUN_S = 12
MEBI = 1024
PROFILE = (
    (994040, 1274, 17644, -1),
    (753115, 839, 7, -1),
    (406205, 723, 7, -1),
    (273396, 1054, 46055, 64),
    (1123344, 190, 633768, 64),
    (318100, 657, 184465, 64),
    (322198, 612, 148090, 64),
    (83123, 1404, 4529, 64),
    (107509, 608, 1784, 64),
    (64550, 326, 64337, 64),
    (45543, 445, 39075, 64),
    (19759, 1258, 18268, -1),
)
SMALL = 340


def _pids(root: Path) -> dict[str, int]:
    return {
        json.loads(path.read_text())["nats"][0]: int(path.stem.rsplit("_", 1)[1])
        for path in (root / "ports").glob("*.ports")
    }


def _resident(pid: int) -> int:
    lines = Path(f"/proc/{pid}/status").read_text().splitlines()
    return int(next(line for line in lines if line.startswith("VmRSS")).split()[1]) // MEBI


def _lost(root: Path, pids: list[int], numbers: list[int]) -> None:
    for pid in pids:
        os.kill(pid, signal.SIGKILL)
    time.sleep(10)
    for number in numbers:
        shutil.rmtree(root / f"store-{number}")


async def _raw(client: Any, name: str) -> dict[str, Any]:
    try:
        return json.loads((await client.request(f"$JS.API.STREAM.INFO.{name}", b"", timeout=5)).data)
    except NatsError:
        return {}


def _all_current(info: dict[str, Any]) -> bool:
    group = info.get("cluster") or {}
    peers = group.get("replicas") or []
    held = len(peers) == COUNT - 1 and all(one.get("current") and not one.get("offline") for one in peers)
    return bool(group.get("leader")) and held


async def _until_current(client: Any, name: str, deadline_s: float = 120) -> float:
    began = time.monotonic()
    while not _all_current(await _raw(client, name)):
        assert time.monotonic() - began < deadline_s, name
        await asyncio.sleep(0.05)
    return time.monotonic() - began


class _Writer:
    def __init__(self, name: str) -> None:
        self.name, self.acked, self.failed, self.worst, self.last = name, [], Counter(), 0.0, time.monotonic()

    def landed(self, payload: str) -> None:
        now = time.monotonic()
        self.worst, self.last = max(self.worst, now - self.last), now
        self.acked.append(payload)

    def gap(self) -> float:
        worst, self.worst = max(self.worst, time.monotonic() - self.last), 0.0
        return worst

    async def run(self, js: JetStreamContext, stop: asyncio.Event) -> None:
        number = 0
        while not stop.is_set():
            payload = f"{self.name}-{number}"
            try:
                await js.publish(f"{self.name}.w", payload.encode(), timeout=1, headers={"Nats-Msg-Id": payload})
            except (NatsError, asyncio.TimeoutError) as error:
                self.failed[type(error).__name__] += 1
                await asyncio.sleep(0.02)
                continue
            self.landed(payload)
            number += 1
            await asyncio.sleep(0.005)

    async def count(self, js: JetStreamContext, stop: asyncio.Event) -> None:
        value, revision = 0, None
        while not stop.is_set():
            headers = {"Nats-Expected-Last-Subject-Sequence": str(revision or 0)}
            try:
                ack = await js.publish("$KV.counter.n", str(value + 1).encode(), timeout=1, headers=headers)
            except (NatsError, asyncio.TimeoutError) as error:
                self.failed[type(error).__name__] += 1
                await asyncio.sleep(0.05)
                try:
                    held = await js.get_last_msg(COUNTER, "$KV.counter.n")
                except (NatsError, asyncio.TimeoutError):
                    continue
                found = int((held.data or b"0").decode())
                assert found >= value, "an acknowledged count went back"
                value, revision = found, held.seq
                continue
            value, revision = value + 1, ack.seq
            self.landed(str(value))
            await asyncio.sleep(0.005)


async def _payloads(js: JetStreamContext, name: str) -> list[str]:
    total = (await js.stream_info(name)).state.messages
    reader = await js.subscribe(f"{name}.>", stream=name, ordered_consumer=True)
    found = [(await reader.next_msg(timeout=10)).data.decode() for _ in range(total)]
    await reader.unsubscribe()
    return found


@pytest.mark.timeout(600)
@pytest.mark.parametrize("paced", [True, False])
def test_measure_raising_under_writes_with_a_server_lost_and_its_disk_empty(tmp_path: Path, paced: bool) -> None:
    lines: list[str] = []

    async def work(urls: list[str]) -> None:
        client = await nats_py.connect(urls, max_reconnect_attempts=-1, reconnect_time_wait=0.1)
        js = client.jetstream(timeout=10)
        names = [f"LOAD{index:02}" for index in range(LOADED)]
        for name in names:
            await js.add_stream(name=name, subjects=[f"{name}.>"], num_replicas=1)
            for index in range(FILLED):
                await client.publish(f"{name}.f{index % 500}", b"x" * 500)
            await client.flush()
        await js.add_stream(name=COUNTER, subjects=["$KV.counter.>"], num_replicas=1, max_msgs_per_subject=64)
        writers = [_Writer(name) for name in names]
        counter = _Writer(COUNTER)
        stop = asyncio.Event()
        tasks = [asyncio.create_task(one.run(js, stop)) for one in writers]
        tasks.append(asyncio.create_task(counter.count(js, stop)))
        every = [*writers, counter]

        def told(step: str) -> None:
            gaps = sorted(one.gap() for one in every)
            failed = sum((one.failed for one in every), Counter())
            acked = sum(len(one.acked) for one in every)
            lines.append(
                f"{step}: longest pause median {gaps[len(gaps) // 2]:.2f} s worst {gaps[-1]:.2f} s, "
                f"acknowledged {acked}, refused so far {dict(failed)}"
            )

        await asyncio.sleep(5)
        told("before")
        began = time.monotonic()
        if paced:
            took = []
            for name in [*names, COUNTER]:
                info = await js.stream_info(name)
                await js.update_stream(config=replace(info.config, num_replicas=COUNT))
                took.append(await _until_current(client, name))
            lines.append(
                f"each stream current after median {sorted(took)[len(took) // 2]:.2f} s worst {max(took):.2f} s"
            )
        else:
            await nats_replicas.raise_all(js, COUNT)
            lines.append(f"raise_all returned after {time.monotonic() - began:.2f} s")
            for name in [*names, COUNTER]:
                await _until_current(client, name)
        lines.append(f"all current after {time.monotonic() - began:.2f} s")
        told("raised")
        leaders = Counter([(await _raw(client, name))["cluster"]["leader"] for name in [*names, COUNTER]])
        lines.append(f"leaders {dict(leaders)}")
        lost = max(leaders, key=lambda name: leaders[name])
        number = int(lost.rsplit("-", 1)[1])
        os.kill(_pids(tmp_path)[urls[number]], signal.SIGKILL)
        await asyncio.sleep(RUN_S)
        told(f"{lost} killed, it led {leaders[lost]} of {len(every)}")
        shutil.rmtree(tmp_path / f"store-{number}")
        config = str(tmp_path / f"server-{number}.conf")
        back = subprocess.Popen(
            [nats_server.binary(), "-c", config], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )
        try:
            began = time.monotonic()
            for name in [*names, COUNTER]:
                await _until_current(client, name)
            lines.append(f"{lost} back with an empty disk, all current after {time.monotonic() - began:.2f} s")
            told("rejoined")
            other = next(index for index in range(COUNT) if index != number)
            os.kill(_pids(tmp_path)[urls[other]], signal.SIGKILL)
            await asyncio.sleep(RUN_S)
            told(f"a second, server {other}, killed")
            stop.set()
            await asyncio.gather(*tasks)
            for one in writers:
                found = await _payloads(js, one.name)
                assert sum(text.startswith("x") for text in found) == FILLED
                written = [text for text in found if not text.startswith("x")]
                assert len(set(written)) == len(written), "a payload is stored twice"
                missing = set(one.acked) - set(written)
                assert not missing, f"{one.name} lost {len(missing)} acknowledged messages"
            last = await js.get_last_msg(COUNTER, "$KV.counter.n")
            assert int((last.data or b"0").decode()) >= int(counter.acked[-1])
            lines.append(f"nothing lost of {sum(len(one.acked) for one in every)} acknowledged")
        finally:
            stop.set()
            await asyncio.gather(*tasks, return_exceptions=True)
            await client.close()
            back.terminate()
            back.wait(20)

    try:
        with nats_server.cluster(tmp_path) as urls:
            asyncio.run(work(urls))
    finally:
        warnings.warn(f"COPIES paced={paced} | " + " | ".join(lines), stacklevel=1)


@pytest.mark.timeout(800)
@pytest.mark.parametrize("share", [16, 5])
def test_measure_the_memory_of_three_copies(tmp_path: Path, share: int) -> None:
    lines: list[str] = []

    async def work(urls: list[str]) -> None:
        pids = _pids(tmp_path)
        client = await nats_py.connect(urls[0], pending_size=64 << 20)
        js = client.jetstream(timeout=60)

        def told(step: str) -> None:
            lines.append(f"{step}: {[_resident(pids[url]) for url in urls]} MiB")

        told("empty")
        for index, (messages, size, subjects, kept) in enumerate(PROFILE):
            name = f"P{index:02}"
            await js.add_stream(name=name, subjects=[f"{name}.>"], num_replicas=1, max_msgs_per_subject=kept)
            for number in range(messages // share):
                await client.publish(f"{name}.{number % max(1, subjects // share):040}", b"x" * max(1, size - 110))
                if number % 2000 == 0:
                    await js.publish(f"{name}.synced", b"")
            await js.publish(f"{name}.last", b"")
        for index in range(SMALL):
            await js.add_stream(name=f"S{index:03}", subjects=[f"S{index:03}.>"], num_replicas=1)
        told("filled")
        await asyncio.sleep(20)
        told("filled and rested")
        names = [f"P{index:02}" for index in range(len(PROFILE))] + [f"S{index:03}" for index in range(SMALL)]
        spread = Counter([(await _raw(client, name))["cluster"]["leader"] for name in names[: len(PROFILE)]])
        lines.append(f"large streams on {dict(spread)}")
        before = {name: (await js.stream_info(name)).state for name in names[: len(PROFILE)]}
        began, peak = time.monotonic(), 0
        for name in names:
            info = await js.stream_info(name)
            await js.update_stream(config=replace(info.config, num_replicas=COUNT))
            await _until_current(client, name, 300)
            peak = max(peak, *(_resident(pids[url]) for url in urls))
        lines.append(
            f"{len(names)} streams, {sum(one.bytes for one in before.values()) >> 20} MiB, raised in "
            f"{time.monotonic() - began:.0f} s, highest {peak} MiB"
        )
        told("raised")
        await asyncio.sleep(40)
        told("raised and rested")
        for name, state in before.items():
            now = (await js.stream_info(name)).state
            assert (now.messages, now.last_seq) == (state.messages, state.last_seq)
        logs = sum(one.stat().st_size for one in (tmp_path / "store-0").rglob("*") if one.is_file())
        lines.append(f"server 0 holds {logs >> 20} MiB on disk")
        await client.close()

    try:
        with nats_server.cluster(tmp_path) as urls:
            asyncio.run(work(urls))
    finally:
        warnings.warn(f"COPIES memory share=1/{share} | " + " | ".join(lines), stacklevel=1)


async def _span(js: JetStreamContext, name: str, first: int, last: int) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    sequence = first
    while sequence <= last:
        try:
            message = await js.get_msg(name, seq=sequence, subject=">", next=True)
        except nats.NotFoundError:
            break
        if not sequence <= int(message.seq or 0) <= last:
            break
        found.append(backup_jetstream._record(message))
        sequence = int(message.seq or 0) + 1
    return found


async def _exported(url: str, store: archive.ObjectStore, names: list[str]) -> str:
    client = await nats_py.connect(url)
    js = client.jetstream()
    streams = {}
    for name in names:
        info = await js.stream_info(name)
        first, last = info.state.first_seq, info.state.last_seq
        step = (last - first + 1) // 16 + 1
        spans = [_span(js, name, at, min(at + step - 1, last)) for at in range(first, last + 1, step)]
        records = [one for part in await asyncio.gather(*spans) for one in part]
        summary = backup_jetstream._Summary(True)
        for one in records:
            summary.add(one)
        size = backup_jetstream.CHUNK
        chunks = [store.put(backup_jetstream._encoded(records[at : at + size])) for at in range(0, len(records), size)]
        streams[name] = {
            "config": info.config.as_dict(),
            "consumers": [],
            "first_seq": first,
            "last_seq": last,
            "chunks": chunks,
            **summary.facts(),
        }
    await client.close()
    kept = {"streams": streams, "buckets": backup_jetstream._buckets(streams)}
    manifest = {"format": backup_jetstream.FORMAT, "part": backup_jetstream.PART, "captured_at": 1.0, **kept}
    return store.put(backup_jetstream._encoded(manifest))


@pytest.mark.timeout(300)
@pytest.mark.parametrize("copies", [1, COUNT])
def test_measure_the_restore_of_an_exported_set(tmp_path: Path, copies: int) -> None:
    async def seed(url: str) -> dict[str, tuple[int, bytes]]:
        client = await nats_py.connect(url)
        js = client.jetstream()
        for bucket, history in (("names", 64), ("hives", 64), ("operator-words", 64)):
            await js.create_key_value(bucket=bucket, history=history)
        for number in range(6000):
            await js.publish(f"$KV.names.key{number % 5000}", f"name {number}".encode())
        hives = await js.key_value("hives")
        for number in range(1500):
            await hives.put(f"hive{number % 3}", f"beat {number}".encode())
        await hives.delete("hive1")
        words = await js.key_value("operator-words")
        await words.put("day", b"w" * 60000)
        held = await _held(client)
        await client.close()
        return held

    async def _held(client: Any) -> dict[str, tuple[int, bytes]]:
        js = client.jetstream()
        found = {}
        for bucket, key in (("names", "key7"), ("names", "key4999"), ("hives", "hive2"), ("operator-words", "day")):
            entry = await (await js.key_value(bucket)).get(key)
            found[f"{bucket}/{key}"] = (entry.revision, entry.value)
        return found

    async def after(url: str) -> tuple[dict[str, tuple[int, bytes]], int, int]:
        client = await nats_py.connect(url)
        js = client.jetstream()
        held = await _held(client)
        hives = await js.key_value("hives")
        revision = await hives.update("hive2", b"written after", last=held["hives/hive2"][0])
        count = (await js.stream_info("KV_names")).config.num_replicas or 1
        await client.close()
        return held, revision, count

    store = archive.ObjectStore(tmp_path / "archive")
    names = ["KV_names", "KV_hives", "KV_operator-words"]
    (tmp_path / "from").mkdir()
    (tmp_path / "to").mkdir()
    with nats_server.cluster(tmp_path / "from") as urls:
        held = asyncio.run(seed(urls[0]))
        digest = asyncio.run(_exported(urls[0], store, names))
    with nats_server.cluster(tmp_path / "to") as urls:
        target = backup_jetstream.Server(urls[0], replicas=copies)
        began = time.monotonic()
        report = backup_jetstream.drill(store, digest, target)
        took = time.monotonic() - began
        warnings.warn(f"COPIES restore copies={copies} | {report} | {took:.1f} s", stacklevel=1)
        assert report["status"] == backup.VERIFIED
        found, revision, count = asyncio.run(after(urls[0]))
    assert found == held
    assert revision == 1502
    assert count == copies


@pytest.mark.timeout(800)
@pytest.mark.parametrize(
    ("case", "shapes", "limit"),
    [
        ("first", ((83123, 1404, 4529, 64), (11629, 894, 11629, 64)), ""),
        ("versions", ((1123344, 190, 633768, 64),), ""),
        ("events", ((994040, 1274, 17644, -1),), ""),
        ("events-limited", ((994040, 1274, 17644, -1),), "2GiB"),
    ],
)
def test_measure_the_highest_memory_while_one_large_stream_is_copied(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    case: str,
    shapes: tuple[tuple[int, int, int, int], ...],
    limit: str,
) -> None:
    if limit:
        monkeypatch.setenv("GOMEMLIMIT", limit)
    lines: list[str] = []

    async def work(urls: list[str]) -> None:
        pids = _pids(tmp_path)
        client = await nats_py.connect(urls[0], pending_size=64 << 20)
        js = client.jetstream(timeout=60)

        def told(step: str) -> None:
            lines.append(f"{step}: {[_resident(pids[url]) for url in urls]} MiB")

        for index, (messages, size, subjects, kept) in enumerate(shapes):
            name = f"P{index:02}"
            await js.add_stream(name=name, subjects=[f"{name}.>"], num_replicas=1, max_msgs_per_subject=kept)
            for number in range(messages):
                await client.publish(f"{name}.{number % subjects:040}", b"x" * max(1, size - 110))
                if number % 2000 == 0:
                    await js.publish(f"{name}.synced", b"")
            await js.publish(f"{name}.last", b"")
        told("filled")
        await asyncio.sleep(20)
        told("rested")
        highest = dict.fromkeys(urls, 0)
        done = asyncio.Event()

        async def watch() -> None:
            while not done.is_set():
                for url in urls:
                    highest[url] = max(highest[url], _resident(pids[url]))
                await asyncio.sleep(0.05)

        watcher = asyncio.create_task(watch())
        for index in range(len(shapes)):
            name = f"P{index:02}"
            info = await js.stream_info(name)
            began = time.monotonic()
            await js.update_stream(config=replace(info.config, num_replicas=COUNT))
            took = await _until_current(client, name, 400)
            now = (await js.stream_info(name)).state
            assert (now.messages, now.last_seq) == (info.state.messages, info.state.last_seq)
            lines.append(f"{info.state.bytes >> 20} MiB current after {time.monotonic() - began:.1f} s ({took:.1f})")
        await asyncio.sleep(5)
        done.set()
        await watcher
        lines.append(f"highest {list(highest.values())} MiB")
        await asyncio.sleep(40)
        told("rested after")
        await client.close()

    try:
        with nats_server.cluster(tmp_path) as urls:
            asyncio.run(work(urls))
    finally:
        warnings.warn(f"COPIES peak {case} | " + " | ".join(lines), stacklevel=1)


@pytest.mark.timeout(500)
@pytest.mark.parametrize("survivor", [0, 1, 2])
@pytest.mark.parametrize("round_", [1, 2])
@pytest.mark.parametrize("together", [True, False], ids=["bothdead", "rolling"])
def test_measure_two_servers_back_on_empty_disks(tmp_path: Path, survivor: int, round_: int, together: bool) -> None:
    lines: list[str] = []
    back: list[subprocess.Popen[bytes]] = []
    gone = [number for number in range(COUNT) if number != survivor]
    try:
        with nats_server.cluster(tmp_path) as urls:
            asyncio.run(_kept(urls[0]))
            pids = [_pids(tmp_path)[urls[number]] for number in gone]
            if together:
                _lost(tmp_path, pids, gone)
            for number, pid in zip(gone, pids, strict=True):
                if not together:
                    _lost(tmp_path, [pid], [number])
                config = str(tmp_path / f"server-{number}.conf")
                back.append(
                    subprocess.Popen(
                        [nats_server.binary(), "-c", config], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
                    )
                )
                lines.append(asyncio.run(_joined(urls[survivor], number)))
            asyncio.run(_whole(urls[survivor]))
            lines.append("all three current, every message read back")
    finally:
        for process in back:
            process.kill()
        warnings.warn(f"COPIES two lost {together=} {survivor=} | " + " | ".join(lines), stacklevel=1)


KEPT = [f"KEPT{index}" for index in range(12)]
EACH = 2000


async def _kept(url: str) -> None:
    client = await nats_py.connect(url)
    js = client.jetstream(timeout=10)
    for name in KEPT:
        await js.add_stream(name=name, subjects=[f"{name}.>"], num_replicas=COUNT)
        for number in range(EACH - 1):
            await client.publish(f"{name}.{number}", b"x" * 200)
        await js.publish(f"{name}.last", b"x")
        await _until_current(client, name)
    await client.close()


async def _joined(url: str, number: int) -> str:
    client = await nats_py.connect(url)
    began, slow, wrong = time.monotonic(), [], []
    for name in KEPT:
        while True:
            info = await _raw(client, name)
            peers = (info.get("cluster") or {}).get("replicas") or []
            mine = next((one for one in peers if one["name"] == f"{nats_server.CLUSTER}-{number}"), {})
            if mine.get("current") and not mine.get("offline") and not mine.get("lag"):
                break
            if time.monotonic() - began > 60:
                slow.append((name, info.get("cluster"), info.get("error")))
                break
            await asyncio.sleep(0.1)
        if info.get("state", {}).get("messages") != EACH:
            wrong.append((name, info.get("state", {}).get("messages"), info.get("cluster")))
    await client.close()
    return f"server {number} joined after {time.monotonic() - began:.1f} s, not current {slow}, wrong count {wrong}"


async def _whole(url: str) -> None:
    client = await nats_py.connect(url)
    js = client.jetstream(timeout=10)
    for name in KEPT:
        await _until_current(client, name, 30)
        assert len(await _payloads(js, name)) == EACH, name
    await client.close()
