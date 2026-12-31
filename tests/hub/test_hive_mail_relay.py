from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext, suppress
from dataclasses import replace
from threading import Barrier, BrokenBarrierError, Lock
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.events.envelope import Envelope
from scripts.events.subjects import subject
from scripts.hive import auth, scope
from scripts.hub.inbox_wake import SIDE_BY_SIDE
from scripts.hub.registry import Registry
from scripts.hub.runner import HubRunner
from scripts.inbox import relay
from scripts.inbox.store import Contended, Gone, InboxError, InboxStore, Item, Moved
from scripts.swarm.store_faults import Changed, StoreGone
from tests.hub.test_inbox_wake import rig as rig

pytestmark = pytest.mark.unit
MEMBERS = scope.members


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


@pytest.mark.parametrize("how", ["arrival", "outbox"])
@pytest.mark.feature("hub-relay-reads-members-once")
def test_the_hub_reads_the_member_records_once_for_all_mail_it_sees_together(
    mail: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    reads: list[object] = []

    def members(client: object) -> dict[str, dict[str, Any]]:
        reads.append(client)
        return {"hive": {}}

    monkeypatch.setattr(scope, "members", MEMBERS)
    monkeypatch.setattr(auth, "members", members)
    observe(mail, how)
    assert mail.rig.inbox.get(mail.item.id).state == "pending"
    assert mail.source.get(mail.item.id).reason == relay.RELAYED
    assert len(reads) == 1
    observe(mail, how)
    assert len(reads) == 2


def wake_of(item: Item) -> Envelope:
    return Envelope(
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


@pytest.mark.feature("hub-relays-burst-side-by-side")
def test_a_burst_of_hive_mail_is_relayed_side_by_side_and_each_arrives_once(
    mail: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    items = [mail.item, *(hive_sends(mail, monkeypatch, "sender", "eng-2@sw") for _ in range(7))]
    together, lock = Barrier(4), Lock()
    overlapped: list[str] = []
    forward = relay.relay_item

    def slow(world: InboxStore, item: Item) -> str:
        with suppress(BrokenBarrierError):
            together.wait(timeout=30)
            with lock:
                overlapped.append(item.id)
        return forward(world, item)

    monkeypatch.setattr(relay, "relay_item", slow)
    reactor = replace(mail.rig.reactor.reactor(), poll=None)
    for item in items:
        mail.rig.bus.events.publish(subject("sw", "inbox-wake", "requested"), wake_of(item))
    hub = HubRunner(mail.rig.bus, Registry([reactor]), "a", clock=lambda: mail.rig.clock.now)
    assert hub.run_once()["inbox-wake"] == ["handled"] * len(items)
    ids = sorted(item.id for item in items)
    assert sorted(overlapped) == ids
    assert sorted(item.id for item in mail.rig.inbox.open_items("eng-2@sw")) == ids
    assert [len(mail.rig.inbox.history(item_id)) for item_id in ids] == [1] * len(ids)


def conflicts(monkeypatch: pytest.MonkeyPatch, lost: int) -> None:
    reading = InboxStore.last_pending
    left = lost

    def last_pending(self: InboxStore, pipe: Any, item: Item) -> bool:
        nonlocal left
        if self.world == "hive" and left:
            left -= 1
            raise Changed("another message of the address left its pending list")
        return reading(self, pipe, item)

    monkeypatch.setattr(InboxStore, "last_pending", last_pending)


@pytest.mark.feature("hub-relays-burst-side-by-side")
def test_a_wake_outlasts_the_write_conflicts_of_all_wakes_beside_it(
    mail: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    conflicts(monkeypatch, SIDE_BY_SIDE - 1)
    observe(mail, "arrival")
    assert mail.source.get(mail.item.id).reason == relay.RELAYED
    assert len(mail.rig.inbox.history(mail.item.id)) == 1


@pytest.mark.feature("hub-relays-burst-side-by-side")
def test_mail_whose_hive_copy_stayed_open_has_arrived_once_and_the_next_look_ends_the_copy(
    mail: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    with monkeypatch.context() as contended:
        conflicts(contended, 1000)
        with pytest.raises(Moved):
            observe(mail, "arrival")
    assert mail.source.get(mail.item.id).state == "pending"
    assert [item.id for item in mail.rig.inbox.open_items("eng-2@sw")] == [mail.item.id]
    observe(mail, "arrival")
    observe(mail, "outbox")
    assert mail.source.get(mail.item.id).reason == relay.RELAYED
    assert [item.id for item in mail.rig.inbox.open_items("eng-2@sw")] == [mail.item.id]
    assert len(mail.rig.inbox.history(mail.item.id)) == 1


@pytest.mark.feature("hub-relays-burst-side-by-side")
def test_the_hub_says_how_long_a_wake_waited_and_what_it_cost(
    mail: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    mail.rig.clock.now += 1500
    observe(mail, "arrival")
    observe(mail, "arrival")
    lines = [line for line in capsys.readouterr().err.splitlines() if f"item={mail.item.id}" in line]
    assert len(lines) == 2
    assert all("waited_ms=1500 took_ms=" in line and "bus_calls=" in line for line in lines)
    assert [line.rsplit(" ", 1)[1] for line in lines] == ["relayed=yes", "relayed=no"]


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
    if how == "moved":
        retained = mail.source.get(gone.id)
        assert (retained.state, retained.reason) == ("cancelled", relay.RELAYED)
    else:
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
    monkeypatch.setattr(relay, "suppress", lambda *errors: nullcontext())
    assert not goes_on()


@pytest.mark.parametrize("kind", ["done", "handoff"])
@pytest.mark.feature("relay-looks-again-before-send")
def test_a_message_settled_after_listing_is_not_copied_and_live_mail_still_arrives(
    mail: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    last = hive_sends(mail, monkeypatch, "sender", "eng-2@sw")
    pending = InboxStore.pending_items

    def listed(store: InboxStore, address: str) -> list[Item]:
        items = pending(store, address)
        if store.world == "hive":
            store.close(mail.item.id, mail.item.address, kind, "passed to another reader" if kind == "handoff" else "")
        return items

    monkeypatch.setattr(InboxStore, "pending_items", listed)
    assert relay.relay(mail.source.redis) == [last.id]
    with pytest.raises(Gone):
        mail.rig.inbox.get(mail.item.id)
    assert [item.id for item in mail.rig.inbox.open_items("eng-2@sw")] == [last.id]
    assert relay.relay(mail.source.redis) == []


@pytest.mark.feature("relay-looks-again-before-send")
def test_a_message_redirected_after_listing_is_not_sent_to_its_old_address(mail: SimpleNamespace) -> None:
    listed = mail.source.get(mail.item.id)
    mail.source.redirect(listed.id, relay.RELAYER, "eng-3@sw", "passed on")
    assert relay.relay_item(mail.source, listed) == ""
    assert mail.rig.inbox.open_items("eng-2@sw") == []
    assert [item.id for item in mail.rig.inbox.open_items("eng-3@sw")] == [listed.id]


@pytest.mark.parametrize("failure", [Gone, StoreGone])
@pytest.mark.feature("relay-looks-again-before-send")
def test_the_fresh_read_skips_only_a_gone_message(
    mail: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, failure: type[Exception]
) -> None:
    def get(item_id: str) -> Item:
        raise failure(item_id)

    monkeypatch.setattr(mail.source, "get", get)
    if failure is Gone:
        assert relay.relay_item(mail.source, mail.item) == ""
    else:
        with pytest.raises(failure):
            relay.relay_item(mail.source, mail.item)
    with pytest.raises(Gone):
        mail.rig.inbox.get(mail.item.id)


@pytest.mark.feature("relay-looks-again-before-send")
def test_the_relay_reads_the_current_item_once_before_its_copy(
    mail: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    get = mail.source.get
    reads: list[str] = []

    def current(item_id: str) -> Item:
        reads.append(item_id)
        return get(item_id)

    monkeypatch.setattr(mail.source, "get", current)
    assert relay.relay_item(mail.source, mail.item) == mail.item.id
    assert reads == [mail.item.id]
    assert mail.rig.inbox.get(mail.item.id).state == "pending"


@pytest.mark.feature("relay-looks-again-before-send")
def test_the_current_message_check_rejects_a_relay_that_trusts_the_listed_item(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.feature_checks.relay_current_message import reads_current

    assert reads_current()
    forward = relay.relay_item

    def stale(world: InboxStore, item: Item) -> str:
        monkeypatch.setattr(world, "get", lambda item_id: item)
        return forward(world, item)

    monkeypatch.setattr(relay, "relay_item", stale)
    assert not reads_current()
