from dataclasses import replace
from typing import cast

import pytest

from scripts.events import memory
from scripts.events.bus import Bus
from scripts.events.config import BusConfig
from scripts.inbox import bus
from scripts.inbox.bus import FeedError, Message, SeatConsumer, SeatFeed, SeatInbox, SeatPublisher
from scripts.inbox.store import InboxError, InboxStore, Item

pytestmark = pytest.mark.unit

SEAT = "eng-1@swarm"
OTHER = "eng-2@swarm"


class Items:
    def __init__(self):
        self.items = {}
        self.session_id = ""

    def add(self, item_id, state="pending"):
        self.items[item_id] = Item(item_id, "alice", "bob", "work", state, 1, 1)

    def get(self, item_id):
        if item_id not in self.items:
            raise InboxError(f"no message {item_id}")
        return self.items[item_id]


class Clock:
    def __init__(self, now):
        self.now = now

    def __call__(self):
        return self.now


class Closing:
    def __init__(self, inner):
        self.inner = inner
        self.closed = 0

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def close(self):
        self.closed += 1
        self.inner.close()


def mailed(shared, seat, item_id):
    SeatInbox(shared, bus._swarm_of(seat)).send(seat, Message(item_id, "alice", "work"))


@pytest.fixture
def seated():
    from scripts.inbox.store import InboxStore
    from tests.store_double import StoreDouble

    store = InboxStore(StoreDouble())
    store.seats.occupy("eng-1@sw", "sw-eng-1", 1)
    return store


def test_seat_of_names_the_seat_a_receiver_still_holds(seated):
    assert bus.seat_of(seated, "sw-eng-1") == "eng-1@sw"
    assert bus.seat_of(seated, "sw-eng-2") == ""
    seated.seats.record_exit("sw-eng-1", "eng-1@sw", "left")
    assert bus.seat_of(seated, "sw-eng-1") == ""


@pytest.mark.feature("seat-feed-follows-receiver-seat")
def test_a_feed_without_a_seat_reader_follows_the_receivers_seat(seated):
    shared = memory.open_bus(BusConfig())
    feed = SeatFeed(lambda: shared, seated, "sw-eng-1", "session-1")
    mailed(shared, "eng-1@sw", "first")
    assert feed.wait(0)
    assert set(feed.held) == {"first"}


@pytest.mark.feature("seat-feed-follows-receiver-seat")
def test_a_feed_binds_each_seat_once_and_rebinds_when_its_receiver_changes_seat(monkeypatch):
    shared = memory.open_bus(BusConfig())
    bound = []
    real_consumer = SeatInbox.consumer

    def consumer(inbox, address, session):
        bound.append(address)
        return real_consumer(inbox, address, session)

    monkeypatch.setattr(SeatInbox, "consumer", consumer)
    seat = [SEAT]
    feed = SeatFeed(lambda: shared, Items(), "bob", "session-1", seat=lambda: seat[0])
    assert not feed.wait(0)
    assert not feed.wait(0)
    assert bound == [SEAT]
    seat[0] = OTHER
    mailed(shared, OTHER, "moved")
    assert feed.wait(0)
    assert not feed.wait(0)
    assert bound == [SEAT, OTHER]
    assert set(feed.held) == {"moved"}


ORDERS = pytest.mark.parametrize("order", [("settle", "wait"), ("wait", "settle")], ids="-".join)


def run_round(feed: SeatFeed, order: tuple[str, str]) -> None:
    steps = {"settle": feed.settle, "wait": lambda: feed.wait(0)}
    for step in order:
        steps[step]()


@pytest.mark.feature("seat-feed-asks-once-a-round")
@ORDERS
def test_a_round_asks_once_whether_its_seat_was_left_however_many_items_it_holds(
    seated: InboxStore, monkeypatch: pytest.MonkeyPatch, order: tuple[str, str]
) -> None:
    shared = cast(Bus, memory.open_bus(BusConfig()))
    asked: list[str] = []
    left = seated.seats.left
    monkeypatch.setattr(seated.seats, "left", lambda name, seat: asked.append(name) or left(name, seat))
    feed = SeatFeed(lambda: shared, seated, "sw-eng-1", "session-1")
    for number in range(20):
        mailed(shared, "eng-1@sw", f"item-{number}")
    asks = []
    for _ in range(4):
        asked.clear()
        run_round(feed, order)
        asks.append(len(asked))
    assert len(feed.held) > 1
    assert asks == [1, 1, 1, 1]


@pytest.mark.feature("seat-feed-asks-once-a-round")
@ORDERS
def test_a_round_without_a_seat_asks_once(order: tuple[str, str]) -> None:
    asked: list[str] = []
    shared = cast(Bus, memory.open_bus(BusConfig()))
    feed = SeatFeed(lambda: shared, Items(), "bob", "session-1", seat=lambda: asked.append("bob") or "")
    run_round(feed, order)
    run_round(feed, order)
    assert len(asked) == 2


@pytest.mark.feature("seat-feed-asks-once-a-round")
@ORDERS
def test_an_agent_that_left_takes_nothing_in_its_next_round_and_its_successor_gets_the_item_once(
    seated: InboxStore, order: tuple[str, str]
) -> None:
    shared = cast(Bus, memory.open_bus(BusConfig()))
    leaving = SeatFeed(lambda: shared, seated, "sw-eng-1", "session-1")
    run_round(leaving, order)
    seated.seats.record_exit("sw-eng-1", "eng-1@sw", "left")
    mailed(shared, "eng-1@sw", "work")
    run_round(leaving, order)
    assert leaving.held == {}
    seated.seats.occupy("eng-1@sw", "sw-eng-2", 2)
    following = SeatFeed(lambda: shared, seated, "sw-eng-2", "session-2")
    run_round(following, order)
    assert set(following.held) == {"work"}
    assert not following.wait(0)
    run_round(leaving, order)
    assert leaving.held == {}


@pytest.mark.feature("seat-feed-asks-once-a-round")
def test_a_feed_asks_nothing_in_its_cooldown_and_its_next_wait_asks_afresh(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = Clock(0.5)
    monkeypatch.setattr(bus.time, "monotonic", clock)
    shared = cast(Bus, memory.open_bus(BusConfig()))
    monkeypatch.setattr(shared, "close", lambda: None)
    seat = [SEAT]
    asked: list[str] = []
    feed = SeatFeed(lambda: shared, Items(), "bob", "session-1", seat=lambda: asked.append(seat[0]) or seat[0])
    with monkeypatch.context() as broken:
        broken.setattr(bus.SeatConsumer, "fetch", lambda consumer, batch, timeout_ms: 1 / 0)
        with pytest.raises(FeedError):
            feed.wait(0)
    asked.clear()
    assert not feed.wait(0)
    assert asked == []
    clock.now += bus.REOPEN_S
    feed.settle()
    seat[0] = OTHER
    mailed(shared, OTHER, "moved")
    assert feed.wait(0)
    assert asked == [SEAT, OTHER]
    assert set(feed.held) == {"moved"}


@pytest.mark.feature("seat-feed-asks-once-a-round")
@pytest.mark.parametrize("fault", ["", "asks at every step", "keeps its first answer"])
def test_the_registered_check_fails_once_a_round_asks_twice_or_keeps_an_old_answer(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    from scripts.feature_checks import seat_feed_round
    from scripts.swarm import fresh_proof

    bind = SeatFeed._bind

    def asking(feed: SeatFeed, step: str) -> SeatConsumer | None:
        feed._answer = None
        return bind(feed, step)

    def keeping(feed: SeatFeed, step: str) -> SeatConsumer | None:
        first = feed._seat()
        feed._seat = lambda: first
        return bind(feed, step)

    if fault:
        monkeypatch.setattr(SeatFeed, "_bind", asking if fault == "asks at every step" else keeping)
    assert seat_feed_round.once() is not bool(fault)
    assert fresh_proof.CHECKS["seat-feed-asks-once"] is seat_feed_round.once


def test_settle_confirms_received_items_and_keeps_unconfirmed_or_missing_items():
    from dataclasses import replace

    shared = memory.open_bus(BusConfig())
    items = Items()
    items.add("waiting")
    items.add("shown", "confirmed")
    items.items["shown"] = replace(items.get("shown"), delivery_session="session-1")
    feed = SeatFeed(lambda: shared, items, "bob", "session-1", seat=lambda: SEAT)
    for item_id in ("waiting", "shown", "gone"):
        mailed(shared, SEAT, item_id)
    assert feed.wait(0)
    assert feed.settle() == ["shown"]
    assert set(feed.held) == {"waiting", "gone"}


def test_a_store_failure_in_settle_is_a_feed_error_naming_it():
    class Broken(Items):
        def get(self, item_id):
            raise RuntimeError("redis gone")

    shared = memory.open_bus(BusConfig())
    feed = SeatFeed(lambda: shared, Broken(), "bob", "session-1", seat=lambda: SEAT)
    mailed(shared, SEAT, "first")
    assert feed.wait(0)
    with pytest.raises(FeedError, match="redis gone"):
        feed.settle()
    assert feed.held == {}


def test_a_feed_without_a_seat_sleeps_out_its_wait(monkeypatch):
    slept = []
    monkeypatch.setattr(bus.time, "sleep", slept.append)
    feed = SeatFeed(lambda: None, Items(), "bob", "session-1", seat=lambda: "")
    assert not feed.wait(250)
    assert slept == [0.25]


@pytest.mark.feature("seat-feed-reconnect")
def test_a_lost_feed_reopens_only_once_its_cooldown_has_passed(monkeypatch):
    clock = Clock(0.5)
    monkeypatch.setattr(bus.time, "monotonic", clock)
    opened = []

    def opener():
        opened.append(Closing(memory.open_bus(BusConfig())))
        return opened[-1]

    feed = SeatFeed(opener, Items(), "bob", "session-1", seat=lambda: SEAT)
    assert not feed.wait(0)
    assert len(opened) == 1
    monkeypatch.setattr(bus.SeatConsumer, "fetch", lambda consumer, batch, timeout_ms: 1 / 0)
    with pytest.raises(FeedError):
        feed.wait(0)
    assert opened[0].closed == 1
    monkeypatch.undo()
    monkeypatch.setattr(bus.time, "monotonic", clock)
    monkeypatch.setattr(bus.time, "sleep", lambda seconds: None)
    clock.now = 0.5 + bus.REOPEN_S - 0.01
    assert not feed.wait(0)
    assert len(opened) == 1
    clock.now = 0.5 + bus.REOPEN_S
    assert not feed.wait(0)
    assert len(opened) == 2
    mailed(opened[1].inner, SEAT, "after")
    assert feed.wait(0)
    feed.close()
    assert opened[1].closed == 1


def test_feed_for_builds_a_nats_feed_for_the_receiving_session(monkeypatch):
    configs, seats = [], []
    monkeypatch.setenv("AGENTIHOOKS_BUS", "nats")
    monkeypatch.setattr(bus, "open_bus", lambda config: configs.append(config) or "opened")
    monkeypatch.setattr(bus, "seat_of", lambda store, me: seats.append((store, me)) or SEAT)
    items = Items()
    items.session_id = "claude-session"
    assert bus.feed_for(items, "bob", "execution")._session == "execution"
    feed = bus.feed_for(items, "bob")
    assert feed._session == "claude-session"
    assert feed._store is items
    assert feed._opener() == "opened"
    assert configs[0].backend == "nats"
    assert feed._seat() == SEAT
    assert seats == [(items, "bob")]
    items.session_id = ""
    assert bus.feed_for(items, "bob")._session == "bob"


@pytest.mark.feature("seat-feed-reconnect")
def test_a_failed_publish_closes_its_bus_and_retries_after_the_cooldown(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    class Unwritable:
        closed = 0

        def for_swarm(self, swarm: str) -> "Unwritable":
            return self

        def state(self, bucket):
            raise OSError("bus refused")

        def close(self):
            Unwritable.closed += 1

    clock = Clock(0.5)
    monkeypatch.setattr(bus.time, "monotonic", clock)
    opened = []
    publisher = SeatPublisher(lambda: opened.append(Unwritable()) or opened[-1])
    item = Item("first", "alice", SEAT, "work", "pending", 1, 1)
    publisher.publish(item)
    assert len(opened) == 1
    assert Unwritable.closed == 1
    assert "bus refused" in capsys.readouterr().err
    clock.now = 0.5 + bus.REOPEN_S - 0.01
    publisher.publish(replace(item, id="second"))
    assert len(opened) == 1
    clock.now = 0.5 + bus.REOPEN_S
    publisher.publish(replace(item, id="third"))
    assert len(opened) == 2


def test_publish_opens_one_nats_publisher_per_process(monkeypatch):
    configs = []
    shared = memory.open_bus(BusConfig())
    monkeypatch.setenv("AGENTIHOOKS_BUS", "nats")
    monkeypatch.setattr(bus, "open_bus", lambda config: configs.append(config) or shared)
    bus._publisher.cache_clear()
    item = Item("first", "alice", SEAT, "work", "pending", 1, 1)
    try:
        bus.publish(item)
        bus.publish(replace(item, id="second"))
    finally:
        bus._publisher.cache_clear()
    assert [config.backend for config in configs] == ["nats"]
    receipts = SeatInbox(shared, "swarm").consumer(SEAT, "session").fetch(5, 0)
    assert [receipt.event.id for receipt in receipts] == ["first", "second"]
