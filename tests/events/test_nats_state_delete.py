"""A name removed from a swarm's state stream leaves its list, with the login a live hub has."""

from collections.abc import Iterator
from typing import Any

import pytest

from scripts.events import nats, nats_batch
from scripts.events.bus import StateConflict
from scripts.events.config import BusConfig
from scripts.events.subjects import subject
from scripts.hive import nats_grant
from scripts.inbox.bus import Message, SeatInbox
from tests.hive.test_nats_grant import _signed
from tests.hive.test_nats_grant import signer as signer

pytestmark = pytest.mark.unit
SEAT = "eng-1@crew"


@pytest.fixture
def hub(signer: Any) -> Iterator[Any]:
    login = _signed(signer, "hub", nats_grant.controller_claims())
    bus: Any = nats.open_bus(BusConfig(backend="nats", url=signer.url, scoped=True, credentials=login))
    try:
        yield bus
    finally:
        bus.close()


def _names(bus: Any, store: Any) -> list[str]:
    """The kinds of the names the stream lists."""
    prefix = f"{subject('crew', 'state', 'inbox')}."
    found: list[str] = bus._loop.run(nats_batch.subjects_under(bus._js, store._stream, f"{prefix}>"))
    return sorted(name.removeprefix(prefix).split(".")[0] for name in found)


@pytest.mark.feature("inbox-send-name-ends")
def test_a_send_name_leaves_the_list_and_the_receipt_name_stays(hub: Any) -> None:
    mail = SeatInbox(hub, "crew")
    reader = mail.consumer(SEAT, "session")
    for item_id in ("closed", "open"):
        mail.send(SEAT, Message(item_id, "alice", "hello"))
    receipts = reader.fetch(1, 1000)
    assert [(receipt.event.id, reader.confirm(receipt)) for receipt in receipts] == [("closed", True)]
    assert _names(hub, mail.state) == ["delivery", "send", "send"]
    mail.forget_send("closed")
    mail.forget_send("closed")
    assert _names(hub, mail.state) == ["delivery", "send"]
    mail.send(SEAT, Message("open", "alice", "hello"))
    assert [receipt.event.id for receipt in reader.fetch(5, 500)] == ["open"]


@pytest.mark.feature("inbox-send-name-ends")
def test_a_delete_takes_every_revision_of_the_key_and_only_at_the_one_it_names(hub: Any) -> None:
    store = hub.for_swarm("crew").state("inbox")
    first = store.create("key", b"one")
    last = store.update("key", b"two", first)
    store.create("other", b"kept")
    for revision in (first, last + 9):
        with pytest.raises(StateConflict):
            store.delete("key", revision)
    with pytest.raises(StateConflict):
        store.delete("never", 1)
    assert store.get("key").value == b"two"
    assert store.delete("key", last) == last
    assert (store.get("key"), store.get("other").value, _names(hub, store)) == (None, b"kept", ["other"])
    assert store.create("key", b"again") > last
