from typing import Never, cast

import pytest

from scripts.events import memory
from scripts.events.config import BusConfig

pytestmark = pytest.mark.unit

SEAT = "eng-1@swarm"


@pytest.fixture
def mail(monkeypatch):
    from scripts.inbox import bus
    from scripts.inbox.store import InboxStore
    from tests.store_double import StoreDouble

    shared = memory.open_bus(BusConfig())
    monkeypatch.setenv("AGENTIHOOKS_BUS", "nats")
    monkeypatch.setattr(bus, "OPEN_WAIT_S", 30.0)
    publisher = bus.SeatPublisher(lambda: shared)
    monkeypatch.setattr(bus, "_publisher", lambda config: publisher)
    yield InboxStore(StoreDouble()), shared
    shared.close()


def test_an_item_sent_to_a_seat_is_published_to_its_bus_inbox_with_its_item_id(mail):
    from scripts.inbox.bus import SeatInbox

    store, shared = mail
    item = store.send("alice", SEAT, "work", ref="ledger:1", task="t1")
    [receipt] = SeatInbox(shared, "swarm").consumer(SEAT, "session").fetch(5, 0)
    assert receipt.event.id == item.id
    assert receipt.event.data == {
        "id": item.id,
        "sender": "alice",
        "text": "work",
        "ref": "ledger:1",
        "fyi": False,
        "task": "t1",
    }


def test_an_item_sent_to_an_agent_name_stays_off_the_bus(mail):
    store, shared = mail
    store.send("alice", "engineer@323133-0001", "work")
    assert shared.events.entries == []


def test_direct_swarm_mail_publishes_a_message_keyed_wake_event(mail, monkeypatch):
    store, shared = mail
    monkeypatch.setattr(store.names, "slug_of", lambda name: "swarm")
    first = store.send("alice", "engineer@323133-0001", "first")
    second = store.send("alice", "engineer@323133-0001", "second")
    reader = shared.events.consumer("wake-proof", "swarm.swarm.inbox-wake.requested")
    events = [delivery.event for delivery in reader.fetch(10, 0)]
    assert [event.key for event in events] == [first.id, second.id]
    assert [event.type for event in events] == ["inbox.wake", "inbox.wake"]
    assert [event.data["address"] for event in events] == [first.address, second.address]


def test_direct_publication_without_a_swarm_does_not_open_an_inbox(mail):
    from scripts.inbox import bus

    store, shared = mail
    item = store.send("alice", "unregistered", "request")
    bus.SeatPublisher(lambda: shared).publish(item)
    bus.publish(item)
    assert shared.events.entries == []


def test_seat_publication_does_not_resolve_an_unneeded_direct_swarm(mail, monkeypatch):
    store, shared = mail

    def refuse_lookup(name):
        pytest.fail("a seat already identifies its swarm")

    monkeypatch.setattr(store.names, "slug_of", refuse_lookup)
    item = store.send("alice", SEAT, "request")
    [delivery] = shared.events.consumer("seat-lookup-proof", "swarm.swarm.inbox-wake.requested").fetch(10, 0)
    assert delivery.event.version == 1
    assert delivery.event.key == item.id


def test_direct_wake_publication_keeps_the_initial_generation(mail, monkeypatch):
    store, shared = mail
    monkeypatch.setattr(store.names, "slug_of", lambda name: "swarm")
    item = store.send("alice", "unregistered", "request")
    [delivery] = shared.events.consumer("direct-version-proof", "swarm.swarm.inbox-wake.requested").fetch(10, 0)
    assert delivery.event.version == 1
    assert delivery.event.key == item.id


def test_without_the_nats_bus_nothing_is_published(mail, monkeypatch):
    monkeypatch.delenv("AGENTIHOOKS_BUS")
    store, shared = mail
    store.send("alice", SEAT, "work")
    assert shared.events.entries == []


@pytest.mark.feature("inbox-cold-first-wake")
def test_a_failed_publish_keeps_the_redis_send_and_says_so(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.inbox import bus
    from scripts.inbox.store import InboxStore
    from tests.store_double import StoreDouble

    attempts = []

    def broken() -> Never:
        attempts.append(1)
        raise OSError("nats unreachable")

    monkeypatch.setenv("AGENTIHOOKS_BUS", "nats")
    publisher = bus.SeatPublisher(broken)
    monkeypatch.setattr(bus, "_publisher", lambda config: publisher)
    store = InboxStore(StoreDouble())
    item = store.send("alice", SEAT, "work")
    assert store.get(item.id).state == "pending"
    assert "nats unreachable" in capsys.readouterr().err
    later = store.send("alice", SEAT, "more")
    assert store.get(later.id).state == "pending"
    assert attempts == [1]
    assert capsys.readouterr().err == ""


@pytest.mark.wall_clock
@pytest.mark.feature("inbox-cold-first-wake")
def test_a_hanging_connect_holds_no_publish_and_is_attempted_once() -> None:
    import threading
    import time
    from typing import cast

    from scripts.events.bus import Bus
    from scripts.inbox import bus
    from scripts.inbox.store import Item

    release = threading.Event()
    attempts = []

    def hanging() -> Bus:
        attempts.append(threading.current_thread().daemon)
        release.wait(5)
        return cast(Bus, memory.open_bus(BusConfig()))

    publisher = bus.SeatPublisher(hanging)
    took = []

    def write(n: int) -> None:
        item = Item(id=f"i{n}", sender="alice", address=SEAT, text="work", state="pending", created_at=0, updated_at=0)
        start = time.monotonic()
        publisher.publish(item)
        took.append(time.monotonic() - start)

    writers = [threading.Thread(target=write, args=(n,), daemon=True) for n in range(8)]
    for writer in writers:
        writer.start()
    for writer in writers:
        writer.join(2)
    release.set()
    assert len(took) == 8
    assert max(took) < 1
    assert attempts == [True]


@pytest.mark.feature("inbox-cold-first-wake")
def test_a_hanging_open_runs_on_a_daemon_thread_and_frees_the_sender() -> None:
    import threading
    from typing import cast

    from scripts.events.bus import Bus
    from scripts.inbox import bus
    from scripts.inbox.store import Item

    release = threading.Event()
    attempts = []

    def hanging() -> Bus:
        attempts.append(threading.current_thread().daemon)
        release.wait(5)
        return cast(Bus, memory.open_bus(BusConfig()))

    publisher = bus.SeatPublisher(hanging)
    item = Item(id="i1", sender="alice", address=SEAT, text="work", state="pending", created_at=0, updated_at=0)
    sender = threading.Thread(target=publisher.publish, args=(item,), daemon=False)
    sender.start()
    sender.join(2)
    held = sender.is_alive()
    release.set()
    assert not held
    assert attempts == [True]


@pytest.mark.wall_clock
@pytest.mark.feature("inbox-cold-first-wake")
@pytest.mark.parametrize("address", [SEAT, "engineer@323133-0001"])
def test_a_cold_publisher_sends_each_first_wake_before_the_sender_returns(address: str) -> None:
    import threading

    from scripts.events.bus import Bus
    from scripts.inbox import bus
    from scripts.inbox.store import Item

    shared = memory.open_bus(BusConfig())
    started = threading.Event()
    release = threading.Event()
    opened = []

    def opening() -> Bus:
        opened.append(threading.current_thread().daemon)
        started.set()
        assert release.wait(30)
        return cast(Bus, shared)

    publisher = bus.SeatPublisher(opening)
    reader = shared.events.consumer("cold-wake-proof", "swarm.swarm.inbox-wake.requested")
    items = [
        Item(id=f"cold-{n}", sender="alice", address=address, text="work", state="pending", created_at=1, updated_at=1)
        for n in range(2)
    ]
    senders = [threading.Thread(target=publisher.publish, args=(item, "swarm"), daemon=True) for item in items]
    release_later = threading.Timer(0.35, release.set)
    try:
        senders[0].start()
        assert started.wait(30)
        senders[1].start()
        release_later.start()
        for sender in senders:
            sender.join(30)
        assert all(not sender.is_alive() for sender in senders)
        events = [delivery.event for delivery in reader.fetch(10, 0)]
        assert sorted(event.key for event in events) == ["cold-0", "cold-1"]
        assert all(event.data == {"address": address} for event in events)
        assert opened == [True]
        publisher.publish(items[0], "swarm")
        assert reader.fetch(10, 0) == []
    finally:
        release.set()
        release_later.cancel()
        for sender in senders:
            if sender.ident is not None:
                sender.join(30)
        shared.close()
