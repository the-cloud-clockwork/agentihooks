"""The stale alerts of one pass of the inbox wake are closed in one ledger write."""

import pytest

from scripts.inbox import wake
from scripts.inbox.store import InboxStore
from scripts.swarm.ledger_client import LedgerRefused, LedgerUnreachable
from scripts.swarm.store import SwarmError
from tests.store_double import StoreDouble, StoreServer

STALE = ["a-gone", "b-gone", "c-gone"]
Write = tuple[str, tuple[str, ...]]


class Recording:
    """A ledger that keeps every write it is asked for: ``all`` with the items of the one write, ``one`` with the item
    of a single close. The one write leaves ``left`` open, a single close of an item in ``refused`` is refused, and
    the one write ends with ``fails``."""

    def __init__(self, left: tuple[str, ...] = (), refused: tuple[str, ...] = (), fails: SwarmError | None = None):
        self.writes: list[Write] = []
        self.left, self.refused, self.fails = left, refused, fails

    def close_items_alerts(self, slug: str, items: list[str], outcome: str) -> set[str]:
        self.writes.append(("all", tuple(items)))
        if self.fails is not None:
            raise self.fails
        return set(self.left) & set(items)

    def close_item_alerts(self, slug: str, item: str, outcome: str) -> None:
        self.writes.append(("one", (item,)))
        if item in self.refused:
            raise LedgerRefused(f"ledger {slug} refused: {item}")


@pytest.fixture
def inbox() -> InboxStore:
    return InboxStore(StoreDouble(StoreServer()))


def alerted(inbox: InboxStore, ids: list[str]) -> str:
    key = inbox.key(wake.ALERTED, "sw")
    inbox.redis.sadd(key, *ids)
    return key


def cleared(ids: list[str]) -> list[str]:
    return [f"cleared the ledger alert for message {one}" for one in ids]


@pytest.mark.feature("inbox-alert-clear-one-write")
def test_the_stale_alerts_of_a_pass_close_in_one_ledger_write(inbox: InboxStore) -> None:
    key, ledger = alerted(inbox, STALE), Recording()
    assert wake.clear_alerts(inbox, "sw", ledger) == cleared(STALE)
    assert ledger.writes == [("all", ("a-gone", "b-gone", "c-gone"))]
    assert inbox.redis.smembers(key) == set()


@pytest.mark.feature("inbox-alert-clear-one-write")
def test_an_open_message_stays_out_of_the_one_write_and_keeps_its_alert(inbox: InboxStore) -> None:
    still_open = inbox.send("sw-eng-2", "sw-eng-1", "still open")
    key, ledger = alerted(inbox, [*STALE, still_open.id]), Recording()
    assert wake.clear_alerts(inbox, "sw", ledger) == cleared(STALE)
    assert ledger.writes == [("all", tuple(STALE))]
    assert inbox.redis.smembers(key) == {still_open.id}


@pytest.mark.feature("inbox-alert-clear-one-write")
def test_what_the_one_write_left_open_is_closed_one_by_one(inbox: InboxStore) -> None:
    key, ledger = alerted(inbox, STALE), Recording(left=("a-gone", "b-gone"), refused=("b-gone",))
    assert wake.clear_alerts(inbox, "sw", ledger) == cleared(["a-gone", "c-gone"])
    assert ledger.writes == [("all", tuple(STALE)), ("one", ("a-gone",)), ("one", ("b-gone",))]
    assert inbox.redis.smembers(key) == {"b-gone"}


@pytest.mark.feature("inbox-alert-clear-one-write")
def test_a_ledger_that_cannot_be_reached_is_asked_once_and_every_alert_stays(inbox: InboxStore) -> None:
    key, ledger = alerted(inbox, STALE), Recording(fails=LedgerUnreachable("ledger sw: the database gave no answer"))
    assert wake.clear_alerts(inbox, "sw", ledger) == []
    assert ledger.writes == [("all", tuple(STALE))]
    assert inbox.redis.smembers(key) == set(STALE)


@pytest.mark.feature("inbox-alert-clear-one-write")
def test_a_one_write_that_fails_with_the_ledger_in_reach_is_followed_by_every_single_close(inbox: InboxStore) -> None:
    key, ledger = alerted(inbox, STALE), Recording(refused=("b-gone",), fails=SwarmError("ledger sw: no such answer"))
    assert wake.clear_alerts(inbox, "sw", ledger) == cleared(["a-gone", "c-gone"])
    assert ledger.writes == [("all", tuple(STALE)), *[("one", (one,)) for one in STALE]]
    assert inbox.redis.smembers(key) == {"b-gone"}


@pytest.mark.feature("inbox-alert-clear-one-write")
def test_a_guard_that_ends_before_the_one_write_writes_nothing(inbox: InboxStore) -> None:
    key, ledger, cursor = alerted(inbox, STALE), Recording(), inbox.key("alert-cursor", "sw")
    assert wake.clear_alerts(inbox, "sw", ledger, guard=lambda: inbox.redis.get(cursor) != "c-gone", limit=8) == []
    assert ledger.writes == []
    assert inbox.redis.smembers(key) == set(STALE)


@pytest.mark.feature("inbox-alert-clear-one-write")
def test_a_guard_that_ends_among_the_single_closes_stops_them(inbox: InboxStore) -> None:
    key, ledger = alerted(inbox, STALE), Recording(left=tuple(STALE))
    assert wake.clear_alerts(inbox, "sw", ledger, guard=lambda: len(ledger.writes) < 2) == cleared(["a-gone"])
    assert ledger.writes == [("all", tuple(STALE)), ("one", ("a-gone",))]
    assert inbox.redis.smembers(key) == {"b-gone", "c-gone"}


@pytest.mark.feature("inbox-alert-clear-one-write")
def test_a_pass_with_nothing_stale_does_not_touch_the_ledger(inbox: InboxStore) -> None:
    still_open = inbox.send("sw-eng-2", "sw-eng-1", "still open")
    key = alerted(inbox, [still_open.id])
    assert wake.clear_alerts(inbox, "sw", None) == []
    assert inbox.redis.smembers(key) == {still_open.id}
