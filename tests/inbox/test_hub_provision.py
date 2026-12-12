import hashlib
import json
from types import SimpleNamespace
from typing import cast
from unittest.mock import Mock

import pytest
from nats.js.errors import NotFoundError

from scripts.events.bus import Bus
from scripts.events.envelope import Envelope
from scripts.events.nats import NatsBus
from scripts.events.subjects import stream_name
from scripts.hive.nats_grant import Signer
from scripts.hub.inbox_wake import InboxWake
from scripts.inbox import bus
from scripts.inbox.store import InboxStore
from tests.events.test_scoped_nats import hub as hub
from tests.events.test_scoped_nats import member
from tests.hive.test_nats_grant import signer as signer


@pytest.mark.feature("hub-seat-inbox-provision")
def test_the_hub_provisions_before_publish_and_a_member_rebinds_after_loss(
    hub: NatsBus, signer: Signer, monkeypatch: pytest.MonkeyPatch
) -> None:
    import fakeredis

    monkeypatch.setattr(bus, "publish", Mock())
    inbox = InboxStore(fakeredis.FakeRedis(decode_responses=True))
    address = "eng-1@rig"
    durable = "inbox-" + hashlib.sha256(json.dumps(("rig", address)).encode()).hexdigest()
    stream = stream_name("rig", "EVENTS")
    scoped = hub.for_swarm("rig")
    client = cast(NatsBus, member(signer))
    receiver = bus.SeatInbox(cast(Bus, client), "rig")
    reactor = InboxWake(cast(Bus, hub), store=SimpleNamespace(redis=inbox.redis), ledger=Mock(), herdr=Mock())
    published = []
    original_publish = scoped.events.publish

    def publish(subject: str, event: Envelope) -> bool:
        if event.type == "inbox.sent":
            info = hub._loop.run(hub._js.consumer_info(stream, durable))
            assert info.config.inactive_threshold is None
            published.append(event.id)
        return original_publish(subject, event)

    monkeypatch.setattr(scoped.events, "publish", publish)
    try:
        with pytest.raises(NotFoundError):
            receiver.consumer(address, "session")
        first = inbox.send("alice", address, "first")
        reactor.flush()
        consumer = receiver.consumer(address, "session")
        [receipt] = consumer.fetch(1, 1000)
        assert receipt.event.id == first.id
        assert consumer.confirm(receipt)
        assert inbox.redis.scard(inbox.key("wake-outbox")) == 0
        before = hub._loop.run(hub._js.consumer_info(stream, durable))
        second = inbox.send("alice", address, "second")
        reactor.flush()
        after = hub._loop.run(hub._js.consumer_info(stream, durable))
        assert after.created == before.created
        [receipt] = consumer.fetch(1, 1000)
        assert receipt.event.id == second.id
        assert consumer.confirm(receipt)
        assert hub._loop.run(hub._js.delete_consumer(stream, durable))
        with pytest.raises(NotFoundError):
            receiver.consumer(address, "session")
        third = inbox.send("alice", address, "third")
        reactor.flush()
        recovered = receiver.consumer(address, "session")
        assert recovered.durable == consumer.durable
        receipts = recovered.fetch(10, 1000)
        assert {entry.event.id for entry in receipts} == {third.id}
        assert all(recovered.confirm(entry) for entry in receipts)
        assert published == [first.id, second.id, third.id]
        consumers = hub._loop.run(hub._js.consumers_info(stream))
        assert [info.name for info in consumers] == [durable]
    finally:
        client.close()


@pytest.mark.feature("hub-seat-inbox-provision")
@pytest.mark.parametrize("legacy", [False, True])
def test_a_recreated_consumer_delivers_unconfirmed_mail_to_its_successor(
    hub: NatsBus, signer: Signer, monkeypatch: pytest.MonkeyPatch, legacy: bool
) -> None:
    import fakeredis

    monkeypatch.setattr(bus, "publish", Mock())
    inbox = InboxStore(fakeredis.FakeRedis(decode_responses=True))
    address = "eng-1@rig"
    reactor = InboxWake(cast(Bus, hub), store=SimpleNamespace(redis=inbox.redis), ledger=Mock(), herdr=Mock())
    item = inbox.send("alice", address, "unconfirmed work")
    reactor.flush()
    client = cast(NatsBus, member(signer))
    try:
        mail = bus.SeatInbox(cast(Bus, client), "rig")
        predecessor = mail.consumer(address, "old")
        [previous] = predecessor.fetch(1, 1000)
        for _ in range(1, hub._config.queue.max_deliver):
            previous.delivery.nak()
            [previous] = predecessor.fetch(1, 1000)
        assert previous.delivery.attempt == hub._config.queue.max_deliver
        if legacy:
            key = predecessor._key(item.id)
            entry = mail.state.get(key)
            assert entry is not None
            record = json.loads(entry.value)
            record.pop("consumer_created", None)
            mail.state.update(key, json.dumps(record).encode(), entry.revision)
        stream = stream_name("rig", "EVENTS")
        assert hub._loop.run(hub._js.delete_consumer(stream, predecessor.durable))
        followup = inbox.send("alice", address, "later work")
        reactor.flush()
        successor = mail.consumer(address, "new")
        receipts = successor.fetch(10, 1000)
        assert {receipt.event.id for receipt in receipts} == {item.id, followup.id}
        assert not predecessor.confirm(previous)
        assert all(successor.confirm(receipt) for receipt in receipts)
        assert successor.fetch(10, 100) == []
    finally:
        client.close()
