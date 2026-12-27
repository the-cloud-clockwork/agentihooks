from typing import Any

import pytest

from scripts.inbox import exits, wake
from scripts.inbox.store import InboxStore
from tests.inbox.test_wake import AGENTS, MASTER_NAME, FakeHerdr, FakeLedger, W, sent_at
from tests.store_double import StoreDouble

pytestmark = pytest.mark.feature("departed-mail-quiet")


@pytest.fixture
def inbox() -> InboxStore:
    return InboxStore(StoreDouble())


@pytest.mark.parametrize("address", ["sw-eng-1", "eng-1@sw"])
@pytest.mark.parametrize("previous_raise", [False, True])
@pytest.mark.feature("departed-mail-quiet")
def test_departure_before_the_raise_leaves_mail_for_the_sweep(
    inbox: InboxStore, address: str, previous_raise: bool
) -> None:
    inbox.seats.occupy("eng-1@sw", "sw-eng-1", 1)
    item = inbox.send("sender", address, "finish the work")
    if previous_raise:
        inbox.note(item.id, wake.TO_MASTER, wake.BY, "previous raise", sent_at(item))
    history = inbox.history(item.id)

    class DepartingHerdr(FakeHerdr):
        def agent_status(self, agent: Any) -> str:
            inbox.seats.record_exit("sw-eng-1", "eng-1@sw", "handed off")
            return "working"

    ledger = FakeLedger()
    wake.wake_pass(inbox, "sw", AGENTS, DepartingHerdr({}), ledger, sent_at(item) + W, W)
    assert inbox.inbox(MASTER_NAME) == []
    assert ledger.alerts == []
    assert inbox.get(item.id).state == "pending"
    assert inbox.history(item.id) == history


@pytest.mark.feature("departed-mail-quiet")
def test_a_departed_reader_missing_from_the_snapshot_is_not_raised(inbox: InboxStore) -> None:
    inbox.seats.occupy("eng-1@sw", "sw-eng-1", 1)
    item = inbox.send("sender", "sw-eng-1", "finish the work")
    wake.wake_pass(inbox, "sw", AGENTS[1:], FakeHerdr({}), FakeLedger(), sent_at(item) + W, W)
    assert inbox.inbox(MASTER_NAME) == []
    assert inbox.get(item.id).state == "pending"


@pytest.mark.feature("departed-mail-quiet")
def test_a_seat_rebound_before_the_raise_waits_for_its_successor(inbox: InboxStore) -> None:
    inbox.seats.occupy("eng-1@sw", "sw-eng-1", 1)
    item = inbox.send("sender", "eng-1@sw", "finish the work")

    class RebindingHerdr(FakeHerdr):
        def agent_status(self, agent: Any) -> str:
            inbox.seats.occupy("eng-1@sw", "sw-eng-2", sent_at(item) + W)
            return "working"

    wake.wake_pass(inbox, "sw", AGENTS, RebindingHerdr({}), FakeLedger(), sent_at(item) + W, W)
    assert inbox.inbox(MASTER_NAME) == []
    assert inbox.get(item.id).state == "pending"
    assert inbox.seats.occupant("eng-1@sw").occupant == "sw-eng-2"


@pytest.mark.parametrize("successor", [False, True])
@pytest.mark.feature("departed-mail-quiet")
def test_held_actionable_mail_reaches_its_successor_or_returns_to_its_sender(
    inbox: InboxStore, successor: bool
) -> None:
    seat = "eng-1@sw"
    inbox.seats.occupy(seat, "sw-eng-1", 1)
    inbox.seats.record_exit("sw-eng-1", seat if successor else "", "handed off")
    item = inbox.send("sender", "sw-eng-1", "finish the work")
    wake.wake_pass(inbox, "sw", AGENTS, FakeHerdr({}), FakeLedger(), sent_at(item) + W, W)
    assert inbox.inbox(MASTER_NAME) == []
    for _ in range(2):
        exits.settle(inbox, "sw-eng-1", seat if successor else "", "handed off")
    if successor:
        inbox.seats.occupy(seat, "sw-eng-2", 2)
        assert [mail.id for mail in inbox.mailbox("sw-eng-2")] == [item.id]
        assert inbox.inbox("sender") == []
    else:
        assert inbox.get(item.id).state == "cancelled"
        assert len(inbox.inbox("sender")) == 1


@pytest.mark.parametrize("successor", [False, True])
@pytest.mark.feature("departed-mail-quiet")
def test_departed_readers_information_ends_without_another_message(inbox: InboxStore, successor: bool) -> None:
    inbox.seats.occupy("eng-1@sw", "sw-eng-1", 1)
    item = inbox.send("sender", "sw-eng-1", "seen, thank you", fyi=True)
    exits.settle(inbox, "sw-eng-1", "eng-1@sw" if successor else "", "handed off")
    assert inbox.inbox("sender") == []
    assert inbox.get(item.id).state in {"done", "cancelled"}


@pytest.mark.parametrize("address", ["sw-eng-1", "operator-desk"])
@pytest.mark.feature("departed-mail-quiet")
def test_live_and_external_readers_keep_the_existing_escalation(
    inbox: InboxStore, monkeypatch: pytest.MonkeyPatch, address: str
) -> None:
    monkeypatch.setattr("scripts.inbox.addresses.get_active_sessions", lambda **kwargs: {"desk": {"name": address}})
    item = inbox.send("sw-eng-1", address, "need a decision")
    ledger = FakeLedger()
    for elapsed in (W, 2 * W):
        wake.wake_pass(inbox, "sw", AGENTS, FakeHerdr({"p1": "working"}), ledger, sent_at(item) + elapsed, W)
    assert len(inbox.inbox(MASTER_NAME)) == 1
    assert len(ledger.alerts) == 1
