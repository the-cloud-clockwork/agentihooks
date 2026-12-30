"""When an inbox reader has to look at all of its mail again."""

from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.inbox import look
from scripts.inbox.look import Look, look_for
from scripts.inbox.store import NOTIFY, InboxStore
from scripts.storage.errors import StoreGone
from tests.store_double import StoreDouble

SEAT = "eng-1@swarm"
PAUSE_S = 5.0


@pytest.fixture
def store() -> InboxStore:
    return InboxStore(StoreDouble(), session_id="session-1")


def quiet(store: InboxStore, me: str = "bob", held: tuple[str, ...] = ()) -> Look:
    """A reader that found nothing and has no news."""
    found = look_for(store, me)
    assert found is not None and found.news()
    found.read(False, held, PAUSE_S)
    assert not found.news()
    return found


def sent(store: InboxStore) -> None:
    store.send("alice", "bob", "hello")


def seated(store: InboxStore) -> None:
    store.seats.occupy(SEAT, "bob", 1)


@pytest.mark.feature("inbox-idle-look-asks-once")
@pytest.mark.parametrize("change", [sent, seated])
def test_a_change_of_what_the_reader_depends_on_is_news_until_it_looked(
    store: InboxStore, change: Callable[[InboxStore], None]
) -> None:
    reader = quiet(store)
    change(store)
    assert reader.news() and reader.news()
    reader.read(False, (), PAUSE_S)
    assert not reader.news()


@pytest.mark.feature("inbox-idle-look-asks-once")
def test_a_new_alias_of_the_reader_is_news(store: InboxStore) -> None:
    store.names.adopt("swarm", "123456", "swarm", "repo")
    me = store.names.next("swarm", "eng")
    reader = quiet(store, me)
    store.names.alias("old-worker", me)
    assert reader.news()


@pytest.mark.feature("inbox-idle-look-asks-once")
def test_a_change_between_the_question_and_the_end_of_the_look_is_news(store: InboxStore) -> None:
    reader = quiet(store)
    reader.rung()
    assert reader.news()
    sent(store)
    reader.read(False, (), PAUSE_S)
    assert reader.news()


@pytest.mark.feature("inbox-idle-look-asks-once")
def test_mail_for_another_agent_is_no_news(store: InboxStore) -> None:
    reader = quiet(store)
    store.send("alice", "carol", "hello")
    assert not reader.news()


@pytest.mark.feature("inbox-idle-look-asks-once")
def test_a_held_item_that_was_settled_is_news(store: InboxStore) -> None:
    item = store.send("alice", "bob", "hello")
    store.deliver(item.id, "bob")
    reader = quiet(store, held=(item.id,))
    store.confirm(item.id, "bob")
    assert reader.news()


@pytest.mark.feature("inbox-idle-look-asks-once")
def test_mail_left_waiting_keeps_every_look_a_full_one(store: InboxStore) -> None:
    reader = quiet(store)
    reader.rung()
    assert reader.news()
    reader.read(True, (), PAUSE_S)
    assert reader.news()


@pytest.mark.feature("inbox-idle-look-asks-once")
@pytest.mark.parametrize(
    ("me", "seat", "slug", "news"),
    [("master@abcdef-0001", "master@swarm", "swarm", True), ("master@abcdef-0001", "master@swarm", "other", False)]
    + [("bob", SEAT, "swarm", False)],
)
def test_items_in_its_own_pool_keep_every_look_of_a_master_a_full_one(
    store: InboxStore, me: str, seat: str, slug: str, news: bool
) -> None:
    store.seats.occupy(seat, me, 1)
    reader = quiet(store, me)
    store.redis.zadd(store.pool.key(slug), {"m-1": 1})
    reader.rung()
    assert reader.news()
    reader.read(False, (), PAUSE_S)
    assert reader.news() is news


@pytest.mark.feature("inbox-idle-look-asks-once")
@pytest.mark.parametrize(("me", "seat", "news"), [("master@abcdef-0001", "master@swarm", True), ("bob", SEAT, False)])
def test_a_master_alone_follows_the_pool_of_its_swarm(store: InboxStore, me: str, seat: str, news: bool) -> None:
    store.seats.occupy(seat, me, 1)
    reader = quiet(store, me)
    store.redis.zadd(store.pool.key("swarm"), {"m-1": 1})
    assert reader.news() is news


@pytest.mark.feature("inbox-idle-look-asks-once")
@pytest.mark.parametrize(
    ("delivered_ago_s", "due_s"), [(None, look.FULL_EVERY_S - PAUSE_S), (290, 10.0), (400, 0.0), (100, 55.0)]
)
def test_a_full_look_is_due_when_an_item_is_and_within_a_minute(
    store: InboxStore, monkeypatch: pytest.MonkeyPatch, delivered_ago_s: int | None, due_s: float
) -> None:
    clock = [1000.0]
    monkeypatch.setattr(look, "now_ms", lambda: 1_800_000_000_000)
    monkeypatch.setattr(look, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    if delivered_ago_s is not None:
        store.redis.zadd(store.key("delivered"), {"m-1": 1_800_000_000_000 - delivered_ago_s * 1000})
    reader = Look(store, "bob")
    assert reader.news()
    reader.read(False, (), PAUSE_S)
    clock[0] += due_s - 0.01
    if due_s:
        assert not reader.news()
    clock[0] += 0.02
    assert reader.news()


class Bell:
    def __init__(self, *heard: dict[str, Any] | None) -> None:
        self.heard = [*heard]

    def get_message(self, timeout: float) -> dict[str, Any] | None:
        return self.heard.pop(0)


def ring(address: str) -> dict[str, Any]:
    return {"type": "message", "channel": NOTIFY, "data": address}


@pytest.mark.feature("inbox-idle-look-asks-once")
def test_only_a_ring_for_an_address_of_the_reader_ends_the_wait_with_news(store: InboxStore) -> None:
    store.seats.occupy(SEAT, "bob", 1)
    reader = quiet(store)
    reader.wait(Bell({"type": "subscribe", "data": 1}, ring("carol"), None), PAUSE_S)
    assert not reader.news()
    for address in ("bob", SEAT):
        bell = Bell(ring("carol"), ring(address), None)
        reader.wait(bell, PAUSE_S)
        assert bell.heard == [None]
        assert reader.news()
        reader.read(False, (), PAUSE_S)
        assert not reader.news()


@pytest.mark.feature("inbox-idle-look-asks-once")
def test_a_cut_while_listening_is_news(store: InboxStore) -> None:
    class Cut:
        def get_message(self, timeout: float) -> None:
            raise StoreGone("the connection was lost")

    reader = quiet(store)
    with pytest.raises(StoreGone):
        reader.wait(Cut(), PAUSE_S)
    assert reader.news()


@pytest.mark.feature("inbox-idle-look-asks-once")
def test_a_login_that_may_not_ask_what_moved_looks_at_everything(
    store: InboxStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(store.redis.store.records, "_direct", False)
    assert look_for(store, "bob") is None


@pytest.mark.feature("inbox-idle-look-asks-once")
def test_an_answer_that_names_no_sequence_is_news(store: InboxStore, monkeypatch: pytest.MonkeyPatch) -> None:
    async def refused(subjects: list[str], **start: int) -> tuple[dict[str, Any], int, int]:
        return {}, -1, 0

    reader = quiet(store)
    monkeypatch.setattr(store.redis.store.records, "_together", refused)
    assert reader.news()


@pytest.mark.feature("inbox-idle-look-asks-once")
def test_a_server_that_lags_moves_nothing_back(store: InboxStore, monkeypatch: pytest.MonkeyPatch) -> None:
    async def behind(subjects: list[str], **start: int) -> tuple[dict[str, Any], int, int]:
        return {}, 3, 0

    monkeypatch.setattr(store.redis.store.records, "_together", behind)
    assert store.redis.moved(["any"], 7) == (False, 7)
