"""A sender is told once that its item was withdrawn, also when the message server goes silent before the notice."""

from collections.abc import Callable
from contextlib import suppress
from typing import Any

import pytest

from scripts.inbox import exits
from scripts.inbox.store import InboxError, InboxStore, Item
from scripts.storage.errors import Changed, NotPermitted, StoreError, StoreGone, StoreSilent
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from tests.inbox.test_exits import seat_mail
from tests.inbox.test_exits_batch import Fleet, fleet, leave, occupy

pytestmark = pytest.mark.unit
_fixture = fleet
SEAT, GONE, LIVE, SENDER = "eng-1@sw", "sw-eng-1", "sw-eng-2", "sender"
EXIT = "finished its task and exited"
Ended = tuple[Item, Callable[[], object]]


@pytest.fixture
def redis() -> Any:
    from tests.store_double import StoreDouble

    return StoreDouble()


def own_mail(inbox: InboxStore, store: RedisStore) -> Ended:
    return inbox.send(SENDER, GONE, "contract"), lambda: exits.settle(inbox, GONE, "", EXIT)


def taken_mail(inbox: InboxStore, store: RedisStore) -> Ended:
    store.seats.occupy(SEAT, GONE, 1)
    item = inbox.send(SENDER, SEAT, "contract")
    inbox.deliver(item.id, GONE)
    return item, lambda: exits.settle(inbox, GONE, "", EXIT)


def peer_mail(inbox: InboxStore, store: RedisStore) -> Ended:
    store.seats.occupy(SEAT, GONE, 1)
    item = inbox.send(SENDER, SEAT, "contract", task="t1")
    store.put_agent("sw", AgentRecord(name=LIVE, lane="eng", task="t2", seat=SEAT))
    store.seats.occupy(SEAT, LIVE, item.created_at + 1)
    return item, lambda: exits.sweep(inbox, "sw", store, dict)


def unfillable_mail(inbox: InboxStore, store: RedisStore) -> Ended:
    store.create(SwarmConfig("sw", "/repo", 2, 1, max_plan=0))
    item, _ = seat_mail(inbox, store, "plan-3@sw", SENDER)
    return item, lambda: exits.sweep(inbox, "sw", store, dict)


PLACES = [own_mail, taken_mail, peer_mail, unfillable_mail]


def fail_notices(patch: pytest.MonkeyPatch, error: Exception, about: str = "", stored: bool = False) -> None:
    """Each notice of the swarm that names ``about`` meets ``error``, after it was stored when ``stored``."""
    send: Callable[..., Item] = InboxStore.send

    def failing(inbox: InboxStore, sender: str, address: str, text: str, *args: Any, **kwargs: Any) -> Item:
        if sender != exits.BY or about not in text:
            return send(inbox, sender, address, text, *args, **kwargs)
        if stored:
            send(inbox, sender, address, text, *args, **kwargs)
        raise error

    patch.setattr(InboxStore, "send", failing)


def told(inbox: InboxStore, item: Item) -> int:
    """How many notices about ``item`` its sender holds over every world."""
    return sum(item.id in notice.text for world in inbox.worlds() for notice in world.inbox(item.sender))


def owed(inbox: InboxStore) -> dict[str, str]:
    found: dict[str, str] = inbox.redis.hgetall(inbox.key("owed-notices"))
    return found


@pytest.mark.feature("ended-agent-sender-told")
@pytest.mark.parametrize("error", [StoreSilent("no answer"), StoreGone("cut")])
@pytest.mark.parametrize("place", PLACES)
def test_a_sender_the_silent_store_kept_untold_is_told_once_by_the_next_sweeps(
    redis: Any, monkeypatch: pytest.MonkeyPatch, place: Callable[..., Ended], error: StoreError
) -> None:
    inbox, store = InboxStore(redis), RedisStore(redis)
    item, end = place(inbox, store)
    with monkeypatch.context() as patch, suppress(StoreGone, StoreSilent):
        fail_notices(patch, error)
        end()
    assert (inbox.get(item.id).state, told(inbox, item)) == ("cancelled", 0)
    for _ in range(2):
        exits.sweep(inbox, "sw", store, dict)
        assert told(inbox, item) == 1
    [notice] = inbox.pending_items(SENDER)
    assert (notice.sender, notice.fyi, owed(inbox)) == (exits.BY, True, {})


@pytest.mark.feature("ended-agent-sender-told")
@pytest.mark.parametrize("place", PLACES)
def test_a_notice_whose_answer_was_lost_is_not_sent_again(
    redis: Any, monkeypatch: pytest.MonkeyPatch, place: Callable[..., Ended]
) -> None:
    inbox, store = InboxStore(redis), RedisStore(redis)
    item, end = place(inbox, store)
    with monkeypatch.context() as patch, suppress(StoreSilent):
        fail_notices(patch, StoreSilent("no answer"), stored=True)
        end()
    assert (told(inbox, item), list(owed(inbox))) == (1, [item.id])
    for _ in range(2):
        exits.sweep(inbox, "sw", store, dict)
    assert (told(inbox, item), owed(inbox)) == (1, {})


@pytest.mark.feature("ended-agent-sender-told")
@pytest.mark.parametrize("place", PLACES)
def test_a_notice_that_was_sent_leaves_nothing_owed(redis: Any, place: Callable[..., Ended]) -> None:
    inbox, store = InboxStore(redis), RedisStore(redis)
    item, end = place(inbox, store)
    end()
    assert (told(inbox, item), owed(inbox)) == (1, {})


@pytest.mark.feature("ended-agent-sender-told")
def test_an_item_of_the_swarm_itself_owes_no_notice(redis: Any) -> None:
    inbox = InboxStore(redis)
    item = inbox.send(exits.BY, GONE, "contract")
    exits.settle(inbox, GONE, "", EXIT)
    assert (inbox.get(item.id).state, told(inbox, item), owed(inbox)) == ("cancelled", 0, {})


@pytest.mark.feature("ended-agent-sender-told")
@pytest.mark.parametrize("stored", [False, True])
def test_a_notice_owed_in_a_hive_is_sent_once_also_when_its_sender_moved(
    fleet: Fleet,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    stored: bool,
) -> None:
    _, store, inbox = fleet
    gone, sender = occupy(store, 1), occupy(store, 2)
    member = inbox.home_store(gone)
    item = member.send(sender, gone, "work")
    leave(store, gone)
    with monkeypatch.context() as patch, suppress(StoreSilent):
        fail_notices(patch, StoreSilent("no answer"), stored=stored)
        exits.settle(inbox, gone, "", EXIT)
    assert (member.world, member.get(item.id).state, told(inbox, item)) == ("m1", "cancelled", int(stored))
    assert list(owed(member)) == [item.id]
    monkeypatch.setattr(InboxStore, "home", lambda self, address: "")
    for _ in range(2):
        exits.sweep(inbox, "sw", store, dict)
    assert (told(inbox, item), owed(member)) == (1, {})


@pytest.mark.feature("ended-agent-sender-told")
def test_a_notice_another_process_is_sending_ends_no_exit_and_is_sent_once(
    redis: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    inbox, store = InboxStore(redis), RedisStore(redis)
    first, end = own_mail(inbox, store)
    second = inbox.send(SENDER, GONE, "another contract")
    with monkeypatch.context() as patch:
        fail_notices(patch, Changed("the notice was written meanwhile"), about=first.id)
        end()
    assert [told(inbox, item) for item in (first, second)] == [0, 1]
    exits.sweep(inbox, "sw", store, dict)
    assert [told(inbox, item) for item in (first, second)] == [1, 1]


@pytest.mark.feature("ended-agent-sender-told")
@pytest.mark.parametrize("error", [InboxError("no such address"), NotPermitted("no such address")])
def test_a_refused_notice_stays_owed_and_the_sweep_goes_on(
    redis: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], error: Exception
) -> None:
    inbox, store = InboxStore(redis), RedisStore(redis)
    items = [own_mail(inbox, store)[0], inbox.send(SENDER, "sw-eng-3", "contract")]
    for name in (GONE, "sw-eng-3"):
        with monkeypatch.context() as patch, suppress(StoreSilent):
            fail_notices(patch, StoreSilent("no answer"))
            exits.settle(inbox, name, "", EXIT)
    refused = next(iter(owed(inbox)))
    with monkeypatch.context() as patch:
        fail_notices(patch, error, about=refused)
        assert exits.sweep(inbox, "sw", store, dict) == []
    assert {item.id: told(inbox, item) for item in items} == {item.id: int(item.id != refused) for item in items}
    assert list(owed(inbox)) == [refused]
    assert f"the notice of message {refused} was refused and stays owed: no such address" in capsys.readouterr().err
    exits.sweep(inbox, "sw", store, dict)
    assert [told(inbox, item) for item in items] == [1, 1]


@pytest.mark.feature("ended-agent-sender-told")
def test_a_notice_of_an_item_whose_life_ended_is_dropped(redis: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    inbox, store = InboxStore(redis), RedisStore(redis)
    item, end = own_mail(inbox, store)
    with monkeypatch.context() as patch, suppress(StoreSilent):
        fail_notices(patch, StoreSilent("no answer"))
        end()
    assert list(owed(inbox)) == [item.id]
    redis.delete(inbox.key("item", item.id))
    exits.sweep(inbox, "sw", store, dict)
    assert (told(inbox, item), owed(inbox)) == (0, {})


@pytest.mark.feature("ended-agent-sender-told")
def test_a_world_that_goes_silent_while_its_notice_is_sent_leaves_the_pass_once(
    redis: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    inbox, store = InboxStore(redis), RedisStore(redis)
    item, end = own_mail(inbox, store)
    late = "sw-eng-3"
    with monkeypatch.context() as patch, suppress(StoreSilent):
        fail_notices(patch, StoreSilent("no answer"))
        end()
    inbox.send("another", late, "late contract")
    with monkeypatch.context() as patch:
        fail_notices(patch, StoreSilent("no answer"))
        [line] = exits.sweep(inbox, "sw", store, dict)
    assert line.startswith("skipped the inbox of the controller this pass")
    assert late in inbox.reopened_exits()
    exits.sweep(inbox, "sw", store, dict)
    assert told(inbox, item) == 1
