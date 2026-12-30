"""What a running inbox reader asks a real message server while nothing waits, and how soon it hands over what comes."""

import os
import secrets
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from scripts.events.request_counts import RequestCounts
from scripts.inbox import channel, record_bell
from scripts.inbox.bus import Message, SeatFeed, SeatInbox
from scripts.inbox.record_client import StoreClient
from scripts.inbox.store import REDELIVER_ENV, InboxStore
from tests.events.nats_server import running
from tests.inbox.records_backend import opened
from tests.inbox.test_channel_server import session

pytestmark = [
    pytest.mark.xdist_group("nats-inbox"),
    pytest.mark.wall_clock,
    pytest.mark.integration,
    pytest.mark.usefixtures("mcp_sdk"),
]
SEAT = "eng-1@swarm"
SOON_S = 10


@pytest.fixture(scope="module")
def url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    with running(tmp_path_factory.mktemp("idle-look") / "nats") as address:
        yield address


@pytest.fixture
def store(url: str) -> Iterator[InboxStore]:
    with opened(url, f"look-{secrets.token_hex(4)}") as client:
        yield InboxStore(client, session_id="session-1")


@pytest.fixture
def feed_bus(url: str) -> Iterator[Any]:
    from scripts.events.config import BusConfig
    from scripts.events.factory import open_bus

    bus = open_bus(BusConfig(backend="nats", url=url))
    yield bus
    bus.close()


@pytest.fixture
def feed(store: InboxStore, feed_bus: Any) -> SeatFeed:
    return SeatFeed(lambda: feed_bus, store, "bob", "session-1")


@pytest.fixture
def looks(monkeypatch: pytest.MonkeyPatch, store: InboxStore, feed_bus: Any) -> list[int]:
    """One entry for each look the reader begins: the requests its two connections had made by then."""
    counts = RequestCounts(Path(os.devnull))
    for bus in (store.redis.store.records.bus, feed_bus):
        counts.attach(bus._nc)
    begun: list[int] = []
    beat: Callable[..., float] = channel._heartbeat

    def heartbeat(*args: Any) -> float:
        begun.append(sum(begun[-1:]) + sum(row["requests"] for row in counts.take()))
        return beat(*args)

    monkeypatch.setattr(channel, "_heartbeat", heartbeat)
    monkeypatch.setattr(channel, "SETTLE_S", 0)
    return begun


async def until(true: Callable[[], object], within_s: float = 60) -> None:
    import anyio

    with anyio.fail_after(within_s):
        while not true():
            await anyio.sleep(0.01)


def silence(monkeypatch: pytest.MonkeyPatch) -> None:
    def unheard(*_: Any) -> None:
        return None

    monkeypatch.setattr(record_bell, "publish", unheard)


@pytest.mark.feature("inbox-idle-look-asks-once")
def test_ten_idle_looks_ask_ten_questions(
    store: InboxStore, feed: SeatFeed, looks: list[int], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(channel, "RECHECK_S", 0.05)
    store.seats.occupy(SEAT, "bob", 1)

    async def idle(send: Any, receive: Any) -> None:
        await until(lambda: len(looks) > 20)

    session(store, idle, feed=feed)
    assert looks[20] - looks[10] == 10


@pytest.mark.feature("inbox-idle-look-asks-once")
@pytest.mark.parametrize("address", ["bob", SEAT])
def test_mail_comes_with_its_ring_and_not_at_the_next_look(
    store: InboxStore, feed: SeatFeed, looks: list[int], monkeypatch: pytest.MonkeyPatch, address: str
) -> None:
    import anyio

    monkeypatch.setattr(channel, "RECHECK_S", 20)
    store.seats.occupy(SEAT, "bob", 1)

    async def ring(send: Any, receive: Any) -> tuple[str, Any]:
        await until(lambda: looks)
        await anyio.sleep(1)
        item = store.send("operator", address, "hello")
        with anyio.fail_after(SOON_S):
            return item.id, await receive()

    _, _, (sent, pushed) = session(store, ring, feed=feed)
    assert pushed["params"]["meta"]["item_id"] == sent


@pytest.mark.feature("inbox-idle-look-asks-once")
def test_mail_for_another_agent_starts_no_look(
    store: InboxStore, feed: SeatFeed, looks: list[int], monkeypatch: pytest.MonkeyPatch
) -> None:
    import anyio

    monkeypatch.setattr(channel, "RECHECK_S", 20)

    async def other(send: Any, receive: Any) -> int:
        await until(lambda: looks)
        await anyio.sleep(1)
        begun = len(looks)
        store.send("alice", "carol", "hello")
        await anyio.sleep(1)
        return len(looks) - begun

    assert session(store, other, feed=feed)[2] == 0


@pytest.mark.feature("inbox-idle-look-asks-once")
@pytest.mark.parametrize("address", ["bob", SEAT])
def test_mail_whose_ring_was_missed_comes_at_the_next_look(
    store: InboxStore, feed: SeatFeed, looks: list[int], monkeypatch: pytest.MonkeyPatch, address: str
) -> None:
    """The agent takes the seat only once mail waits there."""
    import anyio

    silence(monkeypatch)
    monkeypatch.setattr(channel, "RECHECK_S", 0.3)

    async def quiet(send: Any, receive: Any) -> tuple[str, Any, int]:
        await until(lambda: len(looks) > 3)
        item = store.send("alice", address, "hello")
        if address == SEAT:
            store.seats.occupy(SEAT, "bob", 1)
        begun = len(looks)
        with anyio.fail_after(SOON_S):
            pushed = await receive()
        return item.id, pushed, len(looks) - begun

    _, _, (sent, pushed, later) = session(store, quiet, feed=feed)
    assert pushed["params"]["meta"]["item_id"] == sent
    assert later <= 1


@pytest.mark.feature("inbox-idle-look-asks-once")
def test_a_change_no_question_names_is_found_by_the_timed_look(
    store: InboxStore, feed: SeatFeed, looks: list[int], monkeypatch: pytest.MonkeyPatch
) -> None:
    import anyio

    from scripts.inbox import look

    assert look.FULL_EVERY_S <= 60
    silence(monkeypatch)
    monkeypatch.setattr(channel, "RECHECK_S", 0.1)
    monkeypatch.setattr(look, "FULL_EVERY_S", 2)
    ask: Callable[..., tuple[bool, int]] = StoreClient.moved

    def unnamed(client: StoreClient, keys: list[str], after: int) -> tuple[bool, int]:
        return False, ask(client, keys, after)[1]

    monkeypatch.setattr(StoreClient, "moved", unnamed)

    async def missed(send: Any, receive: Any) -> tuple[str, Any]:
        await until(lambda: len(looks) > 3)
        item = store.send("alice", "bob", "hello")
        with anyio.fail_after(SOON_S):
            return item.id, await receive()

    _, _, (sent, pushed) = session(store, missed, feed=feed)
    assert pushed["params"]["meta"]["item_id"] == sent


@pytest.mark.feature("inbox-idle-look-asks-once")
def test_an_unconfirmed_item_waits_again_when_its_window_ends(
    store: InboxStore, feed: SeatFeed, looks: list[int], monkeypatch: pytest.MonkeyPatch
) -> None:
    silence(monkeypatch)
    monkeypatch.setattr(channel, "RECHECK_S", 0.1)
    monkeypatch.setenv(REDELIVER_ENV, "2")
    item = store.send("alice", "carol", "hello")
    store.deliver(item.id, "carol")

    async def ends(send: Any, receive: Any) -> None:
        await until(lambda: store.get(item.id).state == "pending", SOON_S)

    session(store, ends, feed=feed)


@pytest.mark.feature("inbox-idle-look-asks-once")
def test_the_receipt_of_a_seat_item_is_settled_once_the_item_is_confirmed(
    store: InboxStore, feed: SeatFeed, feed_bus: Any, looks: list[int], monkeypatch: pytest.MonkeyPatch
) -> None:
    import anyio

    monkeypatch.setattr(channel, "RECHECK_S", 0.1)
    store.seats.occupy(SEAT, "bob", 1)

    async def confirmed(send: Any, receive: Any) -> None:
        await until(lambda: len(looks) > 3)
        SeatInbox(feed_bus, "swarm").send(SEAT, Message("m-1", "alice", "hello"))
        store.send("alice", SEAT, "hello", item_id="m-1")
        with anyio.fail_after(SOON_S):
            await receive()
        await until(lambda: "m-1" in feed.held, SOON_S)
        store.confirm("m-1", "bob")
        await until(lambda: not feed.held, SOON_S)

    session(store, confirmed, feed=feed)
