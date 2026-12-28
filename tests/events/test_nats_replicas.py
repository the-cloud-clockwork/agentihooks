"""Replica counts of the bus's JetStream streams and buckets, on a three server cluster and against a faked server."""

import asyncio
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock, call

import nats as nats_py
import pytest
from nats.errors import Error as NatsError
from nats.js import JetStreamContext
from nats.js.api import StreamConfig, StreamInfo, StreamsListIterator
from nats.js.errors import APIError

from scripts.events import nats, nats_replicas, state_copy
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
COPIED_STORES = "AGENTIHOOKS_BUS_COPIED_STORES"
PLAIN = ("inbox-wake", "names", "operator-words", "hub-leases", "routing")
INBOX = stream_name(SWARM, "STATE_inbox")
ENTRIES = 20
SETTLE_S = 30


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


def _stores(url: str, copied: str) -> nats.NatsBus:
    """Return a scoped provisioning bus at one replica with the setting ``copied``, its inbox and plain stores open."""
    environ = {"AGENTIHOOKS_BUS_URL": url, "AGENTIHOOKS_BUS_SCOPED": "1", COPIED_STORES: copied}
    bus = nats.open_bus(BusConfig.from_environ(environ))
    bus.for_swarm(SWARM).state("inbox")
    for bucket in PLAIN:
        bus.state(bucket)
    return bus


@pytest.mark.feature("new-stores-start-with-three-copies")
def test_a_listed_store_is_created_with_three_copies_and_every_other_stream_with_one(url: str) -> None:
    _stores(url, " inbox, names,,").close()
    held = asyncio.run(_read(url))
    assert {name for name, (replicas, _) in held.items() if replicas == COUNT} == {INBOX, "KV_names"}
    assert {replicas for name, (replicas, _) in held.items() if name not in {INBOX, "KV_names"}} == {1}


@pytest.mark.feature("new-stores-start-with-three-copies")
def test_a_listed_store_that_exists_keeps_its_one_copy_and_its_messages(url: str) -> None:
    before = _stores(url, "")
    before.for_swarm(SWARM).state("inbox").create("kept", b"inbox")
    before.state("names").create("kept", b"names")
    before.close()
    held = asyncio.run(_read(url))
    assert {replicas for replicas, _ in held.values()} == {1}
    after = _stores(url, ",".join(["inbox", *PLAIN]))
    try:
        entries = [after.for_swarm(SWARM).state("inbox").get("kept"), after.state("names").get("kept")]
    finally:
        after.close()
    assert [entry and entry.value for entry in entries] == [b"inbox", b"names"]
    assert asyncio.run(_read(url)) == held


@pytest.mark.feature("new-stores-start-with-three-copies")
def test_a_copy_into_a_listed_store_that_is_missing_creates_it_with_three_copies(url: str) -> None:
    target = state_copy.NatsTarget(BusConfig.from_environ({"AGENTIHOOKS_BUS_URL": url, COPIED_STORES: "names"}))
    try:
        target.write("names", "kept", b"one")
        target.write("routing", "kept", b"one")
    finally:
        target.close()
    held = asyncio.run(_read(url))
    assert (held["KV_names"], held["KV_routing"]) == ((COUNT, 1), (1, 1))


@pytest.mark.timeout(180)
@pytest.mark.feature("new-stores-start-with-three-copies")
def test_a_new_inbox_goes_on_with_every_entry_when_the_server_that_led_it_stops(tmp_path: Path) -> None:
    with nats_server.cluster(tmp_path / "cluster") as servers:
        buses: dict[str, Any] = {url: _stores(url, "inbox") for url in servers}
        try:
            first = buses[servers[0]]
            written = {
                f"item-{number}": first.for_swarm(SWARM).state("inbox").create(f"item-{number}", b"sent")
                for number in range(ENTRIES)
            }
            gone = first._loop.run(first._js.stream_info(INBOX)).cluster.leader
            stopped = servers[int(gone.rpartition("-")[2])]
            buses.pop(stopped).close()
            inbox = buses[servers.stop(stopped)[0]].for_swarm(SWARM).state("inbox")
            entries = _answered(lambda: [inbox.get(key) for key in written])
            assert [(entry.key, entry.revision, entry.value) for entry in entries if entry] == [
                (key, revision, b"sent") for key, revision in written.items()
            ]
            revision = inbox.update("item-0", b"read", written["item-0"])
            assert inbox.create("item-after", b"sent") == revision + 1 == ENTRIES + 2
        finally:
            for bus in buses.values():
                bus.close()


def _answered[T](read: Callable[[], T]) -> T:
    """Return what ``read`` returns once the servers that are left answer it, or raise its last error."""
    stop = time.monotonic() + SETTLE_S
    while True:
        try:
            return read()
        except (NatsError, TimeoutError):
            if time.monotonic() >= stop:
                raise
            time.sleep(0.2)


@pytest.mark.feature("new-stores-start-with-three-copies")
def test_no_store_is_listed_by_default_and_a_higher_replica_count_holds_for_a_listed_one() -> None:
    assert BusConfig.from_environ({}).new_replicas("inbox") == 1
    listed = {COPIED_STORES: "inbox"}
    assert BusConfig.from_environ(listed).new_replicas("inbox") == COUNT
    assert BusConfig.from_environ({**listed, REPLICAS: "5"}).new_replicas("inbox") == 5
    assert BusConfig.from_environ({**listed, REPLICAS: "2"}).new_replicas("names") == 2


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
    client = SimpleNamespace(connect=AsyncMock(), jetstream=Mock(return_value=js), close=AsyncMock(), options={})
    monkeypatch.setattr(nats, "Client", Mock(return_value=client))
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
    nats.NatsStateStore(loop, js, "hub-github", True, (COUNT, COUNT))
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
