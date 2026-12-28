from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Lock
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.events.envelope import Envelope
from scripts.hive import scope
from scripts.inbox import relay
from scripts.inbox.store import Contended, Gone, InboxError, InboxStore, Item
from scripts.swarm.store_faults import Changed, StoreGone
from tests.hub.test_inbox_wake import rig as rig

pytestmark = pytest.mark.unit


@pytest.fixture
def mail(rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    monkeypatch.setattr(scope, "member", lambda environ=None: "")
    monkeypatch.setattr(scope, "members", lambda redis: ["hive"])
    monkeypatch.setattr(InboxStore, "home", lambda self, address: "hive" if address in {"sender", "local"} else "")
    source = InboxStore(rig.inbox.redis, world="hive")
    with monkeypatch.context() as member:
        member.setattr(scope, "member", lambda environ=None: "hive")
        item = source.send("sender", "eng-2@sw", "hive result", ref="proof:note", fyi=True, task="task")
    event = Envelope(
        id=f"wake-{item.id}",
        type="inbox.wake",
        swarm="sw",
        entity="inbox-wake",
        key=item.id,
        version=1,
        time=item.created_at,
        author=item.sender,
        data={"address": item.address},
    )
    return SimpleNamespace(rig=rig, source=source, item=item, event=event)


def observe(mail: SimpleNamespace, how: str) -> None:
    if how == "arrival":
        mail.rig.reactor.handle(mail.event)
    elif how == "outbox":
        mail.rig.reactor.flush()
    else:
        relay.relay(mail.source.redis)


@pytest.mark.parametrize("how", ["arrival", "outbox", "pass"])
@pytest.mark.feature("hub-relays-hive-mail")
def test_observed_external_hive_mail_arrives_once_without_waiting_for_a_pass(mail: SimpleNamespace, how: str) -> None:
    observe(mail, how)
    destination = mail.rig.inbox.get(mail.item.id)
    assert (
        destination.sender,
        destination.address,
        destination.text,
        destination.ref,
        destination.fyi,
        destination.task,
    ) == (
        "sender",
        "eng-2@sw",
        "hive result",
        "proof:note",
        True,
        "task",
    )
    assert [item.id for item in mail.rig.inbox.open_items("eng-2@sw")] == [mail.item.id]
    assert mail.source.get(mail.item.id).reason == relay.RELAYED
    observe(mail, how)
    assert relay.relay(mail.source.redis) == []
    assert len(mail.rig.inbox.history(mail.item.id)) == 1


@pytest.mark.feature("hub-relays-hive-mail")
def test_hub_and_pass_that_see_the_same_hive_item_deliver_it_once(
    mail: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    sending = InboxStore.send
    together, lock = Barrier(2), Lock()
    attempts = 0

    def send(self: InboxStore, *args: Any, **kwargs: Any) -> Item:
        nonlocal attempts
        if self.world == "" and args[-1] == mail.item.id:
            with lock:
                attempts += 1
                first = attempts <= 2
            if first:
                together.wait(timeout=30)
        return sending(self, *args, **kwargs)

    monkeypatch.setattr(InboxStore, "send", send)
    with ThreadPoolExecutor(max_workers=2) as workers:
        hub = workers.submit(observe, mail, "arrival")
        controller = workers.submit(relay.relay, mail.source.redis)
        hub.result(timeout=60)
        controller.result(timeout=60)
    assert [item.id for item in mail.rig.inbox.open_items("eng-2@sw")] == [mail.item.id]
    assert len(mail.rig.inbox.history(mail.item.id)) == 1
    assert mail.source.get(mail.item.id).reason == relay.RELAYED


@pytest.mark.feature("hub-relays-hive-mail")
def test_a_relay_retries_a_destination_write_conflict_without_losing_source_mail(
    mail: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    sending = InboxStore.send
    attempts = 0

    def send(self: InboxStore, *args: Any, **kwargs: Any) -> Item:
        nonlocal attempts
        if self.world == "":
            attempts += 1
            if attempts == 1:
                raise Changed("destination changed during the watched transaction")
        return sending(self, *args, **kwargs)

    monkeypatch.setattr(InboxStore, "send", send)
    assert relay.relay(mail.source.redis) == [mail.item.id]
    assert attempts == 2
    assert mail.rig.inbox.get(mail.item.id).state == "pending"
    assert mail.source.get(mail.item.id).reason == relay.RELAYED


@pytest.mark.feature("hub-relays-hive-mail")
def test_hub_relay_uses_the_observed_item_instead_of_reading_pending_stores(
    mail: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    def whole_read(*args: Any, **kwargs: Any) -> Any:
        pytest.fail("observing a hive item must not enumerate pending mail or scan store keys")

    monkeypatch.setattr(InboxStore, "pending_items", whole_read)
    monkeypatch.setattr(mail.source.redis, "keys", whole_read)
    monkeypatch.setattr(mail.source.redis, "scan_iter", whole_read)
    observe(mail, "arrival")
    assert mail.rig.inbox.get(mail.item.id).state == "pending"


@pytest.mark.parametrize("how", ["arrival", "outbox", "pass"])
@pytest.mark.parametrize("address,sender", [("local", "sender"), ("master@sw", "stranger"), ("eng-2@sw", "stranger")])
@pytest.mark.feature("hub-relays-hive-mail")
def test_relay_keeps_local_hive_mail_and_refuses_a_foreign_sender(
    mail: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, how: str, address: str, sender: str
) -> None:
    mail.source.withdraw(mail.item.id, "proof", "replace fixture message")
    with monkeypatch.context() as member:
        member.setattr(scope, "member", lambda environ=None: "hive")
        mail.item = mail.source.send(sender, address, "request")
    mail.event = mail.event.__class__(
        id=f"wake-{mail.item.id}",
        type="inbox.wake",
        swarm="sw",
        entity="inbox-wake",
        key=mail.item.id,
        version=1,
        time=mail.item.created_at,
        author=sender,
        data={"address": address},
    )
    observe(mail, how)
    source = mail.source.get(mail.item.id)
    assert source.state == ("cancelled" if address == "master@sw" else "pending")
    if address == "master@sw":
        assert source.reason == relay.FOREIGN_SENDER
    with pytest.raises(Gone):
        mail.rig.inbox.get(mail.item.id)


@pytest.mark.feature("hub-relays-hive-mail")
def test_failed_hub_forwarding_leaves_the_outbox_for_the_next_observation(
    mail: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    sending = InboxStore.send

    def fail(self: InboxStore, *args: Any, **kwargs: Any) -> Item:
        raise RuntimeError("destination unavailable")

    monkeypatch.setattr(InboxStore, "send", fail)
    mail.rig.reactor.flush()
    assert mail.source.get(mail.item.id).state == "pending"
    assert mail.item.id in mail.source.redis.smembers(mail.source.key("wake-outbox"))
    monkeypatch.setattr(InboxStore, "send", sending)
    mail.rig.reactor.flush()
    assert mail.rig.inbox.get(mail.item.id).state == "pending"
    assert mail.source.get(mail.item.id).reason == relay.RELAYED


@pytest.mark.feature("hub-relays-hive-mail")
def test_fresh_check_rejects_a_hub_that_does_not_forward_mail(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.feature_checks.hive_mail_relay import immediate
    from scripts.hub.inbox_wake import InboxWake

    assert immediate()
    monkeypatch.setattr(InboxWake, "handle", lambda self, event: None)
    assert not immediate()


def hive_sends(mail: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, sender: str, address: str) -> Item:
    with monkeypatch.context() as member:
        member.setattr(scope, "member", lambda environ=None: "hive")
        return mail.source.send(sender, address, "result")


def lose_before_withdraw(mail: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, item: Item, how: str) -> None:
    withdrawing = InboxStore.withdraw

    def withdraw(self: InboxStore, item_id: str, by: str, reason: str) -> Item | None:
        if item_id == item.id and how == "moved":
            self.move_world(item_id, mail.rig.inbox, "proof", "moved while the relay read it")
        elif item_id == item.id:
            self.redis.delete(self.key("item", item_id), self.key("history", item_id))
        return withdrawing(self, item_id, by, reason)

    monkeypatch.setattr(InboxStore, "withdraw", withdraw)


@pytest.mark.parametrize("how", ["moved", "ended"])
@pytest.mark.feature("relay-survives-closed-message")
def test_a_message_gone_before_its_withdraw_leaves_the_others_of_the_pass_to_arrive(
    mail: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    gone, last = (hive_sends(mail, monkeypatch, "sender", "eng-2@sw") for _ in range(2))
    lose_before_withdraw(mail, monkeypatch, gone, how)
    ids = [mail.item.id, gone.id, last.id]
    assert relay.relay(mail.source.redis) == ids
    assert sorted(item.id for item in mail.rig.inbox.open_items("eng-2@sw")) == sorted(ids)
    with pytest.raises(Gone):
        mail.source.get(gone.id)
    assert [mail.source.get(item_id).reason for item_id in (mail.item.id, last.id)] == [relay.RELAYED] * 2
    assert relay.relay(mail.source.redis) == []
    assert len(mail.rig.inbox.open_items("eng-2@sw")) == 3


@pytest.mark.feature("relay-survives-closed-message")
def test_a_forged_message_gone_before_its_refusal_leaves_the_next_one_to_arrive(
    mail: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    forged = hive_sends(mail, monkeypatch, "stranger", "master@sw")
    after = hive_sends(mail, monkeypatch, "sender", "master@sw")
    lose_before_withdraw(mail, monkeypatch, forged, "ended")
    assert relay.relay(mail.source.redis) == [mail.item.id, after.id]
    with pytest.raises(Gone):
        mail.rig.inbox.get(forged.id)


@pytest.mark.parametrize("sender", ["sender", "stranger"])
@pytest.mark.parametrize("error", [InboxError, Contended, StoreGone])
@pytest.mark.feature("relay-survives-closed-message")
def test_any_other_store_error_at_the_withdraw_still_leaves_the_relay(
    mail: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, error: type[Exception], sender: str
) -> None:
    item = hive_sends(mail, monkeypatch, sender, "master@sw")
    withdrawing = InboxStore.withdraw

    def withdraw(self: InboxStore, item_id: str, by: str, reason: str) -> Item | None:
        if item_id == item.id:
            raise error("the store did not take it")
        return withdrawing(self, item_id, by, reason)

    monkeypatch.setattr(InboxStore, "withdraw", withdraw)
    with pytest.raises(error, match="the store did not take it"):
        relay.relay(mail.source.redis)


@pytest.mark.feature("relay-survives-closed-message")
def test_the_closed_message_check_rejects_a_relay_that_ends_at_a_gone_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.feature_checks.relay_closed_message import goes_on

    assert goes_on()
    relaying = relay.relay_item

    def ends(world: InboxStore, item: Item) -> str:
        if item.id == "b":
            raise Gone(item.id)
        return relaying(world, item)

    monkeypatch.setattr(relay, "relay_item", ends)
    assert not goes_on()
