"""A restore gives the stores named in AGENTIHOOKS_BUS_COPIED_STORES their three copies, against real nats servers."""

import asyncio
import time
from collections.abc import Awaitable, Callable, Iterator
from pathlib import Path

import nats
import pytest
from nats.errors import Error as NatsError
from nats.js import JetStreamContext, api
from nats.js.errors import NoStreamResponseError

from hooks.memory import archive
from scripts.events.config import COPIED_STORES_ENV, REPLICAS_ENV, BusConfig
from scripts.events.factory import open_bus
from scripts.events.subjects import stream_name, subject
from scripts.swarm_v2 import backup, backup_jetstream
from tests.events import nats_server

pytestmark = pytest.mark.unit

SWARM = "rig"
INBOX = stream_name(SWARM, "STATE_inbox")
NAMES = "KV_names"
PLAIN = "KV_routing"
STREAMS = (INBOX, NAMES, PLAIN)
LISTED = "inbox,names"
ENTRIES = 5
NOW = 1796400000.0
SETTLE_S = 30


@pytest.fixture
def store(tmp_path: Path) -> archive.ObjectStore:
    return archive.ObjectStore(tmp_path / "archive")


@pytest.fixture
def copy(tmp_path: Path, store: archive.ObjectStore) -> str:
    """The set of a server that holds the inbox of a swarm and two plain stores, each entry in order."""
    with nats_server.running(tmp_path / "source") as url:
        bus = open_bus(BusConfig(backend="nats", url=url, scoped=True))
        try:
            for held in (bus.for_swarm(SWARM).state("inbox"), bus.state("names"), bus.state("routing")):
                for number in range(ENTRIES):
                    held.create(f"item-{number}", str(number).encode())
        finally:
            bus.close()
        return backup_jetstream.capture(backup_jetstream.Server(url), store, NOW, STREAMS)


@pytest.fixture
def target(tmp_path: Path) -> Iterator[str]:
    with nats_server.running(tmp_path / "target") as url:
        yield url


async def _asked[T](url: str, ask: Callable[[JetStreamContext], Awaitable[T]]) -> T:
    client = await nats.connect(url)
    try:
        return await ask(client.jetstream())
    finally:
        await client.close()


def _copies(url: str) -> dict[str | None, int | None]:
    async def ask(js: JetStreamContext) -> dict[str | None, int | None]:
        return {name: (await js.stream_info(name)).config.num_replicas for name in STREAMS}

    return asyncio.run(_asked(url, ask))


def _leader(url: str, stream: str) -> int:
    async def ask(js: JetStreamContext) -> int:
        cluster = (await js.stream_info(stream)).cluster
        assert cluster and cluster.leader
        return int(cluster.leader.rpartition("-")[2])

    return asyncio.run(_asked(url, ask))


def _went_on(url: str, stream: str, entry: str) -> tuple[list[bytes | None], int] | str:
    """The entries of a store in their order and the place of a new one, or the error it still gives after SETTLE_S."""

    async def ask(js: JetStreamContext) -> tuple[list[bytes | None], int]:
        found = [(await js.get_msg(stream, sequence)).data for sequence in range(1, ENTRIES + 1)]
        return found, (await js.publish(entry, b"after")).seq

    stop = time.monotonic() + SETTLE_S
    while True:
        try:
            return asyncio.run(_asked(url, ask))
        except (NatsError, TimeoutError) as error:
            if time.monotonic() >= stop:
                return type(error).__name__
            time.sleep(0.2)


@pytest.mark.timeout(180)
@pytest.mark.feature("new-stores-start-with-three-copies")
def test_a_listed_store_goes_on_after_a_forced_restore_when_the_server_that_leads_it_stops(
    copy: str,
    store: archive.ObjectStore,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    with nats_server.cluster(tmp_path / "cluster") as servers:
        backup_jetstream.restore(store, copy, backup_jetstream.Server(servers[0]))
        assert _copies(servers[0]) == {INBOX: 1, NAMES: 1, PLAIN: 1}
        monkeypatch.setenv(COPIED_STORES_ENV, LISTED)
        report = backup_jetstream.drill(store, copy, backup_jetstream.Server(servers[0]), force=True)
        assert report["status"] == backup.VERIFIED
        held = _copies(servers[0])
        left = servers.stop(servers[_leader(servers[0], INBOX)])[0]
        written = [str(number).encode() for number in range(ENTRIES)]
        assert _went_on(left, INBOX, f"{subject(SWARM, 'state', 'inbox')}.after") == (written, ENTRIES + 1)
        assert _went_on(left, NAMES, "$KV.names.after") == (written, ENTRIES + 1)
    assert held == {INBOX: 3, NAMES: 3, PLAIN: 1}
    assert capsys.readouterr().err == ""


def _told(shown: str) -> list[str]:
    """The streams the lines name, each line checked for its counts and for a reason."""
    lines = [line.partition(" gets 1 instead of 3 copies: ") for line in shown.splitlines()]
    assert all(reason for _, _, reason in lines)
    return [start.removeprefix("restore: ") for start, _, _ in lines]


@pytest.mark.timeout(180)
@pytest.mark.feature("new-stores-start-with-three-copies")
def test_a_listed_store_is_restored_with_one_copy_and_a_line_while_one_of_three_servers_is_down(
    copy: str,
    store: archive.ObjectStore,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv(COPIED_STORES_ENV, LISTED)
    with nats_server.cluster(tmp_path / "cluster") as servers:
        left = servers.stop(servers[2])[0]
        report = backup_jetstream.drill(store, copy, backup_jetstream.Server(left))
        assert (report["status"], _copies(left)) == (backup.VERIFIED, {INBOX: 1, NAMES: 1, PLAIN: 1})
    assert _told(capsys.readouterr().err) == [INBOX, NAMES]


@pytest.mark.timeout(180)
@pytest.mark.feature("new-stores-start-with-three-copies")
def test_a_listed_store_is_restored_with_three_copies_while_one_of_four_servers_is_down(
    copy: str,
    store: archive.ObjectStore,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv(COPIED_STORES_ENV, LISTED)
    with nats_server.cluster(tmp_path / "cluster", 4) as servers:
        left = servers.stop(servers[3])[0]
        report = backup_jetstream.drill(store, copy, backup_jetstream.Server(left))
        assert (report["status"], _copies(left)) == (backup.VERIFIED, {INBOX: 3, NAMES: 3, PLAIN: 1})
    assert capsys.readouterr().err == ""


@pytest.mark.feature("new-stores-start-with-three-copies")
def test_a_listed_store_is_restored_with_one_copy_and_a_line_into_a_cluster_of_two_servers(
    copy: str,
    store: archive.ObjectStore,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv(COPIED_STORES_ENV, LISTED)
    with nats_server.cluster(tmp_path / "cluster", 2) as servers:
        report = backup_jetstream.drill(store, copy, backup_jetstream.Server(servers[0]))
        assert (report["status"], _copies(servers[0])) == (backup.VERIFIED, {INBOX: 1, NAMES: 1, PLAIN: 1})
    assert _told(capsys.readouterr().err) == [INBOX, NAMES]


@pytest.mark.feature("new-stores-start-with-three-copies")
def test_a_listed_store_is_restored_with_one_copy_and_a_line_into_a_single_server(
    copy: str,
    target: str,
    store: archive.ObjectStore,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv(COPIED_STORES_ENV, LISTED)
    report = backup_jetstream.drill(store, copy, backup_jetstream.Server(target))
    assert (report["status"], _copies(target)) == (backup.VERIFIED, {INBOX: 1, NAMES: 1, PLAIN: 1})
    assert _told(capsys.readouterr().err) == [INBOX, NAMES]


@pytest.mark.feature("new-stores-start-with-three-copies")
def test_a_restore_into_a_single_server_still_fails_when_every_stream_is_to_have_three_copies(
    copy: str,
    target: str,
    store: archive.ObjectStore,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv(COPIED_STORES_ENV, LISTED)
    monkeypatch.setenv(REPLICAS_ENV, "3")
    assert backup_jetstream.drill(store, copy, backup_jetstream.Server(target))["status"] == backup.FAILED
    assert capsys.readouterr().err == ""


@pytest.mark.feature("new-stores-start-with-three-copies")
def test_another_refusal_of_a_listed_store_ends_the_restore_and_tells_nothing_of_copies(
    copy: str,
    store: archive.ObjectStore,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    async def taken(js: JetStreamContext) -> None:
        await js.add_stream(name="FOREIGN", subjects=["$KV.names.>"])

    monkeypatch.setenv(COPIED_STORES_ENV, "names")
    with nats_server.cluster(tmp_path / "cluster") as servers:
        asyncio.run(_asked(servers[0], taken))
        report = backup_jetstream.drill(store, copy, backup_jetstream.Server(servers[0]))
    assert report["status"] == backup.FAILED
    assert "overlap" in report["error"]
    assert capsys.readouterr().err == ""


@pytest.mark.timeout(180)
@pytest.mark.feature("new-stores-start-with-three-copies")
@pytest.mark.parametrize("size", [2, 3], ids=["never-had-a-third", "one-is-down"])
def test_a_restore_is_whole_when_the_server_it_talks_to_hears_late_of_the_new_streams(
    copy: str,
    store: archive.ObjectStore,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    size: int,
) -> None:
    monkeypatch.setenv(COPIED_STORES_ENV, LISTED)
    with nats_server.cluster(tmp_path / "cluster", size, late=backup_jetstream.GAP) as servers:
        for spare in servers[2:]:
            servers.stop(spare)
        report = backup_jetstream.drill(store, copy, backup_jetstream.Server(servers[0]))
        assert (report["status"], _copies(servers[0])) == (backup.VERIFIED, {INBOX: 1, NAMES: 1, PLAIN: 1})
        assert {_leader(servers[0], stream) for stream in STREAMS} != {0}


@pytest.mark.feature("new-stores-start-with-three-copies")
def test_a_restore_into_a_stream_nobody_listens_for_ends_in_the_error(
    copy: str,
    target: str,
    store: archive.ObjectStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created = backup_jetstream._created  # pyright: ignore[reportPrivateUsage]

    async def gone(js: JetStreamContext, stream: api.StreamConfig, replicas: int, copies: int) -> api.StreamInfo:
        info = await created(js, stream, replicas, copies)
        await js.delete_stream(str(stream.name))
        return info

    monkeypatch.setattr(backup_jetstream, "_created", gone)
    monkeypatch.setattr(backup_jetstream, "HEARD_S", 0.5)
    with pytest.raises(NoStreamResponseError):
        backup_jetstream.drill(store, copy, backup_jetstream.Server(target))
