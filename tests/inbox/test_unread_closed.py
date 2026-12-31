from typing import Any
from unittest.mock import patch

import pytest

from scripts.inbox.relay import RELAYED
from scripts.inbox.store import InboxStore, Item
from tests.inbox.test_unread_notice import READER, SENDER, Pass, hub_pass, tick_pass, working
from tests.inbox.test_wake import MASTER_NAME, FakeLedger, W
from tests.store_double import StoreDouble

pytestmark = pytest.mark.feature("unread-closed-counts")


def stale_pointer(inbox: InboxStore, item: Item, address: str) -> None:
    inbox.redis.zadd(inbox.key("pending", address), {item.id: item.created_at})
    inbox.redis.sadd(inbox.key("waiting"), address)
    inbox.redis.sadd(inbox.key("indexed"), address)


@pytest.mark.feature("unread-closed-counts")
def test_pending_readers_exclude_closed_and_wrong_address_pointers() -> None:
    inbox = InboxStore(StoreDouble())
    closed = inbox.send(SENDER, READER, "settled work")
    inbox.close(closed.id, READER, "done", "work completed")
    history = inbox.history(closed.id)
    stale_pointer(inbox, closed, READER)
    elsewhere = inbox.send(SENDER, "another-reader", "other work")
    stale_pointer(inbox, elsewhere, READER)
    real = inbox.send(SENDER, READER, "real unread work")

    assert inbox.pending_items(READER) == [real]
    assert {item.id for item in inbox.pending()} == {elsewhere.id, real.id}
    assert inbox.get(closed.id).state == "done"
    assert inbox.history(closed.id) == history


@pytest.mark.parametrize("one_pass", [tick_pass, hub_pass])
@pytest.mark.feature("unread-closed-counts")
def test_closed_pointers_do_not_inflate_notices_or_suppress_real_alerts(one_pass: Pass) -> None:
    inbox = InboxStore(StoreDouble())
    closed = inbox.send(SENDER, READER, "settled work")
    inbox.close(closed.id, READER, "done", "work completed")
    stale_pointer(inbox, closed, READER)
    real = inbox.send(SENDER, READER, "real unread work")
    ledger = FakeLedger()

    for number in range(1, 4):
        one_pass(inbox, working(), ledger, real.created_at + number * W)

    [notice] = inbox.inbox(MASTER_NAME)
    assert notice.text.startswith(f"Nobody has read 1 messages to {READER}. The oldest is message {real.id}")
    assert ledger.alert_keys == [("inbox", real.id)]
    assert inbox.get(closed.id).state == "done"


@pytest.mark.parametrize("closed", [False, True])
@pytest.mark.feature("unread-closed-counts")
def test_world_move_keeps_the_existing_relay_copy_and_retires_its_source(closed: bool) -> None:
    redis = StoreDouble()
    source = InboxStore(redis, world="source")
    target = InboxStore(redis, world="", keep_seat=True)
    with patch("scripts.hive.scope.member", return_value="source"):
        original = source.send(SENDER, READER, "original work")
    relayed = target.send(SENDER, "another-reader", original.text, item_id=original.id)
    target.about(relayed.id, "tasks/receiving")
    if closed:
        target.close(relayed.id, relayed.address, "done", "receiving work completed")
    received, history = target.get(relayed.id), target.history(relayed.id)

    moved = source.move_world(original.id, target, "swarm", "moved to the controller")

    assert moved == received
    assert target.get(relayed.id) == received
    assert target.history(relayed.id) == history
    assert target.entry_of(relayed.id) == "tasks/receiving"
    assert source.get(original.id).state == "cancelled"
    assert source.get(original.id).reason == RELAYED
    assert source.pending() == []
    assert target.pending_items(READER) == []
    assert target.pending_items(relayed.address) == ([] if closed else [received])


@pytest.mark.feature("unread-closed-counts")
def test_world_move_watches_a_destination_created_during_transfer() -> None:
    redis = StoreDouble()
    source = InboxStore(redis, world="source")
    with patch("scripts.hive.scope.member", return_value="source"):
        original = source.send(SENDER, READER, "original work")
    target = InboxStore(redis, world="", keep_seat=True)
    created = []

    def persist(pipe: Any) -> None:
        if not created:
            target.persist = None
            created.append(target.send(SENDER, "another-reader", original.text, item_id=original.id))

    target.persist = persist
    moved = source.move_world(original.id, target, "swarm", "moved to the controller")

    assert moved == created[0]
    assert target.get(original.id) == created[0]
    assert source.get(original.id).reason == RELAYED


@pytest.mark.feature("unread-closed-counts")
def test_world_move_reuses_a_relay_shadow_without_losing_real_unread_work() -> None:
    redis = StoreDouble()
    member = InboxStore(redis, world="source")
    controller = InboxStore(redis, world="", keep_seat=True)
    with patch("scripts.hive.scope.member", return_value=member.world):
        original = member.send(SENDER, READER, "real unread work")
    received = controller.send(SENDER, READER, original.text, item_id=original.id)
    member.withdraw(original.id, "swarm", RELAYED)

    moved = controller.move_world(received.id, member, "swarm", "reader moved back to its hive")

    assert moved is not None and moved.state == "pending"
    assert member.pending_items(READER) == [moved]
    ledger = FakeLedger()
    for number in range(1, 4):
        hub_pass(member, working(), ledger, moved.created_at + number * W)
    assert ledger.alert_keys == [("inbox", moved.id)]


@pytest.mark.feature("unread-closed-counts")
def test_fresh_check_detects_closed_pending_pointers() -> None:
    from scripts.feature_checks import unread_closed_counts
    from scripts.feature_checks.registered import unread_closed_counts as registered

    assert registered.check is unread_closed_counts.pending_only
    assert registered.check()
    pending = InboxStore.pending_items

    def inflated(self: InboxStore, address: str) -> list[Item]:
        rows = self._listed(self._pending_ids(address), address)
        return rows

    with patch.object(InboxStore, "pending_items", inflated):
        assert not registered.check()
    assert InboxStore.pending_items is pending
