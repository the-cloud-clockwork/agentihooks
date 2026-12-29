from collections.abc import Callable
from dataclasses import replace

import pytest

from scripts.inbox import wake
from scripts.inbox.store import InboxStore, Item
from scripts.swarm.store import MASTER, AgentRecord
from scripts.swarm_ledger import ledger_alerts
from tests.inbox.test_wake import AGENTS, MASTER_NAME, FakeHerdr, FakeLedger, W, events, run
from tests.store_double import StoreDouble

pytestmark = pytest.mark.feature("unread-notice-once")

READER = "sw-eng-1"
SENDER = "sw-eng-2"
Pass = Callable[[InboxStore, FakeHerdr, FakeLedger, int], None]


@pytest.fixture
def inbox() -> InboxStore:
    return InboxStore(StoreDouble())


def tick_pass(inbox: InboxStore, herdr: FakeHerdr, ledger: FakeLedger, now: int) -> None:
    run(inbox, herdr, ledger, now)


def hub_pass(inbox: InboxStore, herdr: FakeHerdr, ledger: FakeLedger, now: int) -> None:
    for item in inbox.pending():
        wake.wake_item(inbox, "sw", AGENTS, herdr, ledger, item, wake._Clock(now, W, 0))


def alert_about(inbox: InboxStore, item: Item, address: str = READER, source: str = ledger_alerts.INBOX) -> Item:
    alert = {"id": "al-1-0", "source": source, "text": f"{wake._operator_text(item)} (message {item.id})"}
    return inbox.send(ledger_alerts.SENDER, address, ledger_alerts.message("sw", alert))


def working() -> FakeHerdr:
    return FakeHerdr({"p1": "working"})


@pytest.mark.parametrize("one_pass", [tick_pass, hub_pass])
@pytest.mark.feature("unread-notice-once")
def test_twenty_unread_messages_and_one_alert_give_one_notice_after_three_passes(
    inbox: InboxStore, one_pass: Pass
) -> None:
    mail = [inbox.send(SENDER, READER, f"finish part {n}") for n in range(20)]
    alert = alert_about(inbox, mail[0])
    ledger = FakeLedger()
    for n in range(1, 4):
        one_pass(inbox, working(), ledger, alert.created_at + n * W)
    [notice] = inbox.inbox(MASTER_NAME)
    assert notice.text.startswith(f"Nobody has read 20 messages to {READER}. The oldest is message {mail[0].id} from ")
    assert "finish part 0" in notice.text
    assert sorted(ledger.alert_keys) == sorted(("inbox", item.id) for item in mail)
    assert events(inbox, notice.id) == [] and "escalated_master" not in events(inbox, alert.id)


@pytest.mark.feature("unread-notice-once")
def test_a_later_unread_message_renews_the_open_notice_in_place(inbox: InboxStore) -> None:
    first = inbox.send(SENDER, READER, "review my diff")
    ledger = FakeLedger()
    run(inbox, working(), ledger, first.created_at + W)
    [notice] = inbox.inbox(MASTER_NAME)
    assert notice.text.startswith(f"Nobody has read message {first.id} from {SENDER} to {READER}: review my diff.")
    inbox.read(notice.id, MASTER_NAME)
    second = inbox.send(SENDER, READER, "and the docs")
    inbox.send(SENDER, READER, "thank you", fyi=True)
    run(inbox, working(), ledger, second.created_at + 2 * W)
    [renewed] = inbox.inbox(MASTER_NAME)
    assert (renewed.id, renewed.state) == (notice.id, "read")
    assert renewed.text.startswith(f"Nobody has read 2 messages to {READER}. The oldest is message {first.id} from ")
    [step] = [entry for entry in inbox.history(second.id) if entry.get("event") == wake.TO_MASTER]
    assert wake.raised_id(step) == notice.id


@pytest.mark.feature("unread-notice-once")
def test_the_next_unread_message_after_a_closed_notice_reaches_the_master_again(inbox: InboxStore) -> None:
    first = inbox.send(SENDER, READER, "review my diff")
    ledger = FakeLedger()
    run(inbox, working(), ledger, first.created_at + W)
    [notice] = inbox.inbox(MASTER_NAME)
    inbox.close(notice.id, MASTER_NAME, "done", "asked the reader")
    inbox.close(first.id, READER, "done", "reviewed")
    second = inbox.send(SENDER, READER, "and the docs")
    run(inbox, working(), ledger, second.created_at + W)
    [again] = inbox.open_items(MASTER_NAME)
    assert again.id != notice.id and second.id in again.text and first.id not in again.text


@pytest.mark.feature("unread-notice-once")
def test_two_addresses_with_unread_mail_give_one_notice_each(inbox: InboxStore) -> None:
    agents = [*AGENTS, AgentRecord("sw-eng-3", "eng", "t3", pane_id="p3")]
    mail = [inbox.send(SENDER, address, "finish it") for address in (READER, "sw-eng-3", READER, "sw-eng-3")]
    run(inbox, FakeHerdr({}), FakeLedger(), mail[-1].created_at + W, agents)
    texts = [notice.text for notice in inbox.inbox(MASTER_NAME)]
    assert len(texts) == 2
    assert all(any(f"2 messages to {address}." in text for text in texts) for address in (READER, "sw-eng-3"))


@pytest.mark.parametrize("state", ["idle", "working"])
@pytest.mark.feature("unread-notice-once")
def test_an_unread_alert_about_an_unread_message_wakes_and_raises_nothing(inbox: InboxStore, state: str) -> None:
    item = inbox.send(SENDER, "someone-gone", "finish it")
    alert = alert_about(inbox, item)
    inbox.close(item.id, "someone-gone", "done", "finished")
    herdr, ledger = FakeHerdr({"p1": state}), FakeLedger()
    for n in range(6):
        run(inbox, herdr, ledger, alert.created_at + n * W)
    assert herdr.prompts == [] and ledger.alerts == [] and inbox.inbox(MASTER_NAME) == []
    assert events(inbox, alert.id) == ["escalated_operator"]


@pytest.mark.feature("unread-notice-once")
def test_a_notice_about_unread_mail_never_wakes_its_reader(inbox: InboxStore) -> None:
    text = wake._master_text([inbox.send(SENDER, "someone-gone", "finish it")])
    notice = inbox.send(wake.BY, READER, text, ref="inbox-escalation:abc")
    herdr, ledger = FakeHerdr({"p1": "idle"}), FakeLedger()
    for n in range(6):
        run(inbox, herdr, ledger, notice.created_at + n * W)
    assert herdr.prompts == [] and ledger.alerts == [] and events(inbox, notice.id) == []


@pytest.mark.feature("unread-notice-once")
def test_an_alert_about_other_trouble_and_a_login_notice_still_wake(inbox: InboxStore) -> None:
    trouble = alert_about(inbox, inbox.send(SENDER, "someone-gone", "x"), source=ledger_alerts.SYNC)
    login = inbox.send(wake.BY, READER, "The login ends soon", ref="inbox-escalation:login-warning:host:1")
    herdr = FakeHerdr({"p1": "idle"})
    run(inbox, herdr, FakeLedger(), login.created_at + 1)
    assert events(inbox, trouble.id) == ["woken"] and events(inbox, login.id) == ["woken"]


@pytest.mark.feature("unread-notice-once")
def test_an_operator_message_still_escalates_and_its_close_clears_its_alert(inbox: InboxStore) -> None:
    order = inbox.send("operator", READER, "stop the drill")
    other = inbox.send(SENDER, READER, "review my diff")
    ledger = FakeLedger()
    for n in range(1, 4):
        run(inbox, working(), ledger, other.created_at + n * W)
    [notice] = inbox.inbox(MASTER_NAME)
    assert order.id in notice.text and "from operator" in notice.text
    assert events(inbox, order.id) == ["escalated_master", "escalated_operator"]
    assert sorted(ledger.alert_keys) == sorted([("inbox", order.id), ("inbox", other.id)])
    inbox.close(order.id, READER, "done", "stopped")
    run(inbox, working(), ledger, other.created_at + 5 * W)
    assert [item for _, item, _ in ledger.cleared] == [order.id]


@pytest.mark.parametrize("frozen", [True, False])
@pytest.mark.feature("unread-notice-once")
def test_a_notice_no_live_master_can_answer_is_replaced_at_one_that_can(inbox: InboxStore, frozen: bool) -> None:
    lead = AgentRecord(MASTER_NAME, MASTER, MASTER, pane_id="pm", seat="master@sw")
    spare = AgentRecord("sw-master-2", MASTER, MASTER, pane_id="pm2", seat="master-2@sw")
    inbox.seats.occupy("master@sw", MASTER_NAME, at=1)
    inbox.seats.occupy("master-2@sw", "sw-master-2", at=1)
    first = inbox.send(SENDER, READER, "review my diff")
    run(inbox, working(), FakeLedger(), first.created_at + W, [AGENTS[0], lead, spare])
    [notice] = inbox.open_items("master@sw")
    second = inbox.send(SENDER, READER, "and the docs")
    left = [replace(lead, input_prompt="Which phase next?"), spare] if frozen else [spare]
    run(inbox, working(), FakeLedger(), notice.created_at + W - 1, [AGENTS[0], *left])
    assert inbox.open_items("master-2@sw") == []
    inbox.note(notice.id, wake.TO_OPERATOR, wake.BY, "stays at its master", notice.created_at)
    run(inbox, working(), FakeLedger(), second.created_at + W, [AGENTS[0], *left])
    [raised] = inbox.open_items("master-2@sw")
    assert raised.id != notice.id and "2 messages" in raised.text
