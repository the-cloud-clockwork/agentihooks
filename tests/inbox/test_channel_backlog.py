from typing import Any

import pytest

from scripts.inbox import channel, seen
from scripts.inbox.store import InboxStore, Item, now_ms, redelivery_ms
from scripts.swarm.control_notifications import CONTROL_REF

pytestmark = [pytest.mark.xdist_group("mcp-sdk"), pytest.mark.usefixtures("mcp_sdk")]


class Session:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self.broken = False

    async def send(self, message: Any) -> None:
        if self.broken:
            raise OSError("the pipe is closed")
        self.sent.append(message.message.params)

    @property
    def items(self) -> list[str]:
        return [note["meta"]["item_id"] for note in self.sent if "item_id" in note["meta"]]

    @property
    def lists(self) -> list[dict[str, Any]]:
        return [note for note in self.sent if "item_id" not in note["meta"]]


class Clock:
    def __init__(self) -> None:
        self.at = now_ms()

    def __call__(self) -> int:
        return self.at


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    clock = Clock()
    monkeypatch.setattr(channel, "now_ms", clock)
    return clock


@pytest.fixture
def inbox(channel_backend: tuple[Any, InboxStore]) -> InboxStore:
    return InboxStore(channel_backend[1].redis, session_id="s1")


def _pass(inbox: InboxStore, session: Session, pushed: channel.Pushed) -> None:
    import anyio

    anyio.run(channel._deliver, inbox, "bob", session, pushed)


def _mail(inbox: InboxStore, count: int, **fields: Any) -> list[Item]:
    return [inbox.send("alice", "bob", f"message {n}", **fields) for n in range(count)]


def _states(inbox: InboxStore, items: list[Item]) -> set[str]:
    return {inbox.get(item.id).state for item in items}


@pytest.mark.feature("inbox-backlog-one-list")
def test_a_seat_that_starts_on_sixty_unread_items_gets_one_list_and_none_is_marked_delivered(
    inbox: InboxStore, clock: Clock
) -> None:
    items = _mail(inbox, 60)
    session, pushed = Session(), channel.Pushed()
    for _ in range(5):
        _pass(inbox, session, pushed)
        inbox.confirm_shown("bob", now_ms() + 1)
    [note] = session.sent
    assert note["meta"] == {"sender": "inbox", "waiting": "60", "sent_at_ms": str(clock.at)}
    assert note["content"].startswith("60 messages wait in your inbox.")
    assert "agentihooks msg inbox --unread" in note["content"]
    named = [line.split()[0] for line in note["content"].splitlines()[1:-1]]
    assert named == [item.id for item in reversed(items[-10:])]
    assert _states(inbox, items) == {"pending"}


@pytest.mark.feature("inbox-backlog-one-list")
def test_the_list_names_work_before_information_and_cuts_a_long_line(inbox: InboxStore, clock: Clock) -> None:
    work = inbox.send("alice", "bob", "x" * 500 + "\nsecond line")
    news = _mail(inbox, 12, fyi=True)
    session = Session()
    _pass(inbox, session, channel.Pushed())
    lines = session.lists[0]["content"].splitlines()[1:-1]
    assert lines[0] == f"{work.id} from alice: {'x' * 160}"
    assert lines[1:] == [f"{item.id} from alice, information: {item.text}" for item in reversed(news[-9:])]


@pytest.mark.parametrize("count, whole", [(5, 5), (6, 0)])
@pytest.mark.feature("inbox-backlog-one-list")
def test_five_waiting_items_come_whole_and_six_come_as_a_list(
    inbox: InboxStore, clock: Clock, count: int, whole: int
) -> None:
    items = _mail(inbox, count)
    session = Session()
    _pass(inbox, session, channel.Pushed())
    assert session.items == [item.id for item in items[:whole]]
    assert len(session.lists) == (0 if whole else 1)


@pytest.mark.feature("inbox-backlog-one-list")
def test_an_operator_message_behind_sixty_items_comes_first_whole_and_alone(inbox: InboxStore, clock: Clock) -> None:
    _mail(inbox, 60)
    his = inbox.send("operator", "bob", "stop the release")
    session, pushed = Session(), channel.Pushed()
    _pass(inbox, session, pushed)
    assert session.sent[0]["content"] == "stop the release"
    assert session.items == [his.id]
    assert his.id not in session.lists[0]["content"]
    assert session.lists[0]["meta"]["waiting"] == "60"
    second = inbox.send("operator", "bob", "and mail me")
    _pass(inbox, session, pushed)
    assert session.items == [his.id, second.id]
    assert len(session.lists) == 1


@pytest.mark.feature("inbox-backlog-one-list")
def test_an_operator_message_passes_the_limits_of_a_session_that_confirms_nothing(
    inbox: InboxStore, clock: Clock
) -> None:
    session, pushed = Session(), channel.Pushed()
    for _ in range(3):
        _mail(inbox, 5)
        _pass(inbox, session, pushed)
        clock.at += channel.MINUTE_MS
    assert len(pushed.held) == channel.UNCONFIRMED_MAX
    his = inbox.send("operator", "bob", "answer me")
    _pass(inbox, session, pushed)
    assert session.items[-1] == his.id


@pytest.mark.feature("inbox-backlog-one-list")
def test_a_control_notice_under_the_operators_name_waits_in_the_list(inbox: InboxStore, clock: Clock) -> None:
    _mail(inbox, 6)
    inbox.send("operator", "bob", "paused the swarm", ref=f"{CONTROL_REF}1", fyi=True)
    session = Session()
    _pass(inbox, session, channel.Pushed())
    assert session.items == []
    assert session.lists[0]["meta"]["waiting"] == "7"


@pytest.mark.feature("inbox-backlog-one-list")
def test_new_mail_behind_a_list_is_named_in_the_next_list_a_minute_later(inbox: InboxStore, clock: Clock) -> None:
    _mail(inbox, 8)
    session, pushed = Session(), channel.Pushed()
    _pass(inbox, session, pushed)
    late = inbox.send("alice", "bob", "one more")
    clock.at += channel.MINUTE_MS - 1
    _pass(inbox, session, pushed)
    assert len(session.lists) == 1
    clock.at += 1
    _pass(inbox, session, pushed)
    assert len(session.lists) == 2
    assert late.id in session.lists[1]["content"]
    clock.at += channel.MINUTE_MS
    _pass(inbox, session, pushed)
    assert len(session.lists) == 2


@pytest.mark.feature("inbox-backlog-one-list")
def test_a_list_nobody_acted_on_is_sent_again_after_the_redelivery_window(inbox: InboxStore, clock: Clock) -> None:
    items = _mail(inbox, 8)
    session, pushed = Session(), channel.Pushed()
    _pass(inbox, session, pushed)
    clock.at += redelivery_ms() - 1
    _pass(inbox, session, pushed)
    assert len(session.lists) == 1
    clock.at += 1
    _pass(inbox, session, pushed)
    assert len(session.lists) == 2
    assert _states(inbox, items) == {"pending"}


@pytest.mark.feature("inbox-backlog-one-list")
def test_a_redelivery_window_of_zero_repeats_the_list_no_more_than_once_a_minute(
    inbox: InboxStore, clock: Clock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_INBOX_REDELIVER_S", "0")
    _mail(inbox, 6)
    session, pushed = Session(), channel.Pushed()
    for _ in range(3):
        _pass(inbox, session, pushed)
    assert len(session.lists) == 1
    clock.at += channel.MINUTE_MS
    _pass(inbox, session, pushed)
    assert len(session.lists) == 2


@pytest.mark.feature("inbox-backlog-one-list")
def test_arrivals_one_by_one_are_held_to_five_pushes_a_minute_though_each_is_confirmed(
    inbox: InboxStore, clock: Clock
) -> None:
    session, pushed = Session(), channel.Pushed()
    items = []
    for _ in range(9):
        items += _mail(inbox, 1)
        _pass(inbox, session, pushed)
        inbox.confirm_shown("bob", now_ms() + 1)
    assert session.items == [item.id for item in items[:5]]
    assert session.lists == []
    clock.at += channel.MINUTE_MS
    _pass(inbox, session, pushed)
    assert session.items == [item.id for item in items]


@pytest.mark.feature("inbox-backlog-one-list")
def test_a_list_whose_write_failed_is_sent_by_the_next_pass(inbox: InboxStore, clock: Clock) -> None:
    items = _mail(inbox, 7)
    session, pushed = Session(), channel.Pushed()
    session.broken = True
    with pytest.raises(OSError):
        _pass(inbox, session, pushed)
    session.broken = False
    _pass(inbox, session, pushed)
    assert len(session.lists) == 1
    assert _states(inbox, items) == {"pending"}


@pytest.mark.feature("inbox-backlog-one-list")
def test_the_last_items_behind_a_list_come_whole(inbox: InboxStore, clock: Clock) -> None:
    items = _mail(inbox, 8)
    session, pushed = Session(), channel.Pushed()
    _pass(inbox, session, pushed)
    assert [item.id for item in seen.claim(inbox, "bob")] == [item.id for item in items[:5]]
    _pass(inbox, session, pushed)
    assert session.items == [item.id for item in items[5:]]
    assert len(session.lists) == 1


@pytest.mark.feature("inbox-backlog-one-list")
def test_the_tool_call_path_hands_over_the_operators_item_before_older_ones(inbox: InboxStore) -> None:
    items = _mail(inbox, 6)
    his = inbox.send("operator", "bob", "stop")
    assert [item.id for item in seen.claim(inbox, "bob")] == [his.id, *(item.id for item in items[:4])]
    assert [item.id for item in seen.claim(inbox, "bob")] == [item.id for item in items[4:]]
