"""A closed message leaves no send name in the inbox stream of its swarm; its receipt name stays and refuses a repeat."""

import hashlib
import json
from collections.abc import Callable
from dataclasses import replace
from types import SimpleNamespace
from typing import Any, cast

import pytest

from scripts.events import memory
from scripts.events.bus import Bus
from scripts.events.config import BusConfig, QueuePolicy
from scripts.hub.inbox_wake import InboxWake
from scripts.inbox.bus import Message, SeatInbox
from scripts.inbox.relay import RELAYED, RELAYER
from scripts.inbox.store import SWEEP_RETRY_MS, InboxStore, Item, replied
from tests.hub.test_inbox_wake import rig as rig

pytestmark = pytest.mark.unit

SEAT = "eng-1@sw"
CLOSED_NAMES = "closed-names"
WINDOW_MS = 120_001


def _hash(*parts: str) -> str:
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()


def _names(rig: Any, item_id: str) -> tuple[bool, bool]:
    """Whether the send name and the receipt name of a message are held."""
    state = SeatInbox(rig.reactor.bus, "sw").state
    return state.get(f"send.{_hash(item_id)}") is not None, state.get(
        f"delivery.{_hash('sw', SEAT, item_id)}"
    ) is not None


def _notes(store: InboxStore) -> int:
    return store.redis.zcard(store.key(CLOSED_NAMES))


def _sent(rig: Any, store: InboxStore | None = None) -> Item:
    item = (store or rig.inbox).send("sender", SEAT, "read this request")
    rig.reactor.flush()
    assert _names(rig, item.id)[0]
    return item


def _message(item: Item) -> Message:
    return Message(item.id, item.sender, item.text, item.ref, item.fyi, item.task)


@pytest.mark.feature("inbox-send-name-ends")
@pytest.mark.parametrize(
    "finish",
    [
        lambda store, item_id: store.close(item_id, "sender", "done", "it is merged"),
        lambda store, item_id: store.close(item_id, "sender", "cancel"),
        lambda store, item_id: store.withdraw(item_id, "swarm", "the agent left"),
    ],
)
def test_the_send_name_stays_while_the_message_is_open_and_ends_once_it_closed(
    rig: SimpleNamespace, finish: Callable[[InboxStore, str], Any]
) -> None:
    item, other = _sent(rig), _sent(rig)
    rig.inbox.read(item.id, SEAT)
    rig.reactor.flush()
    assert _names(rig, item.id)[0]
    finish(rig.inbox, item.id)
    rig.reactor.flush()
    assert (_names(rig, item.id)[0], _names(rig, other.id)[0], _notes(rig.inbox)) == (False, True, 0)


@pytest.mark.feature("inbox-send-name-ends")
def test_an_event_that_comes_again_after_the_send_name_ended_is_refused(rig: SimpleNamespace) -> None:
    tick = [0]
    bus = cast(Bus, memory.open_bus(BusConfig(queue=QueuePolicy(ack_wait_ms=10)), clock=lambda: tick[0]))
    rig.reactor = InboxWake(bus, store=rig.store, herdr=rig.herdr, ledger=rig.ledger, clock=lambda: rig.clock.now)
    item = _sent(rig)
    reader = SeatInbox(bus, "sw").consumer(SEAT, "session")
    [receipt] = reader.fetch(5, 0)
    assert reader.confirm(receipt)
    rig.inbox.close(item.id, "sender", "done", "it is merged")
    rig.reactor.flush()
    assert _names(rig, item.id) == (False, True)
    tick[0] += WINDOW_MS
    SeatInbox(bus, "sw").send(SEAT, _message(item))
    assert SeatInbox(bus, "sw").consumer(SEAT, "successor").fetch(5, 0) == []


@pytest.mark.feature("inbox-send-name-ends")
def test_a_repeated_send_finds_the_first_one_while_its_message_is_open(rig: SimpleNamespace) -> None:
    item = _sent(rig)
    mail = SeatInbox(rig.bus, "sw")
    first = mail.send(SEAT, _message(item))
    rig.clock.now += WINDOW_MS
    rig.reactor.flush()
    assert mail.send(SEAT, _message(item)) == first
    with pytest.raises(ValueError, match="different message"):
        mail.send(SEAT, replace(_message(item), text="changed"))


@pytest.mark.feature("inbox-send-name-ends")
def test_the_cancelled_copy_of_a_relayed_message_leaves_the_name_to_the_open_one(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.hive import scope

    monkeypatch.setattr(scope, "member", lambda: "hive")
    member = InboxStore(rig.inbox.redis, world="hive")
    item = member.send("sender", SEAT, "read this request")
    monkeypatch.setattr(scope, "member", lambda: "")
    monkeypatch.setattr(scope, "members", lambda redis: ["hive"])
    rig.inbox.send("sender", SEAT, item.text, item_id=item.id)
    rig.reactor.flush()
    member.withdraw(item.id, RELAYER, RELAYED)
    assert _notes(member) == 1
    rig.reactor.flush()
    assert (_names(rig, item.id)[0], _notes(member)) == (True, 0)
    rig.inbox.close(item.id, "sender", "done", "it is merged")
    rig.reactor.flush()
    assert (_names(rig, item.id)[0], _notes(rig.inbox)) == (False, 0)


@pytest.mark.feature("inbox-send-name-ends")
def test_a_message_that_opened_again_keeps_its_name(rig: SimpleNamespace) -> None:
    item = _sent(rig)
    rig.inbox.close(item.id, "sender", "done", replied("answer"))
    answer = replace(item, id="answer", ref=item.id, sender=SEAT)
    assert rig.inbox.reopen(answer, "ledger", "refused") is not None
    rig.reactor.flush()
    assert (_names(rig, item.id)[0], _notes(rig.inbox)) == (True, 0)
    rig.inbox.close(item.id, "sender", "done", "it is merged")
    rig.reactor.flush()
    assert not _names(rig, item.id)[0]


@pytest.mark.feature("inbox-send-name-ends")
def test_a_message_open_in_another_world_than_the_closed_copy_keeps_its_name(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.hive import scope

    item = _sent(rig)
    monkeypatch.setattr(scope, "member", lambda: "hive")
    InboxStore(rig.inbox.redis, world="hive").send("sender", SEAT, item.text, item_id=item.id)
    monkeypatch.setattr(scope, "member", lambda: "")
    monkeypatch.setattr(scope, "members", lambda redis: ["hive"])
    rig.inbox.close(item.id, "sender", "done", "it is merged")
    rig.reactor.flush()
    assert (_names(rig, item.id)[0], _notes(rig.inbox)) == (True, 0)


@pytest.mark.feature("inbox-send-name-ends")
def test_a_removal_that_failed_is_named_and_tried_again_an_hour_later(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    broken, other = _sent(rig), _sent(rig)
    state = SeatInbox(rig.bus, "sw").state
    delete, name = state.delete, f"send.{_hash(broken.id)}"

    def refused(key: str, revision: int) -> int:
        if key == name:
            raise ConnectionError("no answer")
        return delete(key, revision)

    for item in (broken, other):
        rig.inbox.close(item.id, "sender", "done", "it is merged")
    with monkeypatch.context() as patched:
        patched.setattr(state, "delete", refused)
        rig.reactor.flush()
    assert (_names(rig, broken.id)[0], _names(rig, other.id)[0], _notes(rig.inbox)) == (True, False, 1)
    assert f"item={broken.id} keeps its send name: ConnectionError: no answer" in capsys.readouterr().err
    rig.reactor.flush()
    assert _names(rig, broken.id)[0]
    rig.clock.now += SWEEP_RETRY_MS
    rig.reactor.flush()
    assert (_names(rig, broken.id)[0], _notes(rig.inbox)) == (False, 0)


@pytest.mark.feature("inbox-send-name-ends")
@pytest.mark.parametrize("removed_before", [False, True])
def test_a_message_whose_wake_goes_out_after_its_close_leaves_no_name(
    rig: SimpleNamespace, removed_before: bool
) -> None:
    item = _sent(rig)
    outbox = rig.inbox.key("wake-outbox")
    if not removed_before:
        rig.inbox.redis.sadd(outbox, item.id)
    rig.inbox.close(item.id, "sender", "done", "it is merged")
    rig.reactor.flush()
    if removed_before:
        rig.inbox.redis.sadd(outbox, item.id)
        rig.reactor.flush()
    assert (_names(rig, item.id)[0], _notes(rig.inbox), rig.inbox.redis.scard(outbox)) == (False, 0, 0)


@pytest.mark.feature("inbox-send-name-ends")
def test_a_hub_that_lost_its_lease_removes_no_name(rig: SimpleNamespace) -> None:
    item = _sent(rig)
    rig.inbox.close(item.id, "sender", "done", "it is merged")
    rig.reactor.flush(lambda: False)
    assert (_names(rig, item.id)[0], _notes(rig.inbox)) == (True, 1)


@pytest.mark.feature("inbox-send-name-ends")
def test_a_refused_repeat_of_a_message_closed_before_this_build_notes_nothing(rig: SimpleNamespace) -> None:
    item = _sent(rig)
    rig.inbox.close(item.id, "sender", "done", "it is merged")
    rig.inbox.redis.delete(rig.inbox.key(CLOSED_NAMES))
    rig.inbox.renew(item.id)
    rig.reactor.flush()
    assert (_names(rig, item.id)[0], _notes(rig.inbox)) == (True, 0)
