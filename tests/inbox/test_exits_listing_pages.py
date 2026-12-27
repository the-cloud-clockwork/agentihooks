"""The exits sweep lists the swarm's names a page a pass while the marker of a whole listing is missing."""

from typing import Any

import pytest

from scripts.events.bus import CallRanOut
from scripts.inbox import exits, seats
from scripts.inbox.store import SETTLED_EXITS, InboxStore
from scripts.storage.errors import StoreGone, StoreSilent
from scripts.swarm import naming
from scripts.swarm.name_state import NameState
from scripts.swarm.store import RedisStore, SwarmConfig

pytestmark = pytest.mark.unit
POINTER = f"{seats.PREFIX}-of:"
PAGE = 4


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> RedisStore:
    from tests.store_double import StoreDouble

    monkeypatch.setattr(seats, "EXITS_PAGE", PAGE)
    saved = RedisStore(StoreDouble())
    saved.create(SwarmConfig("sw", ".", 1, 0, state="paused"))
    saved.names.mint_code("sw", "sw", ".")
    return saved


def lost(store: RedisStore, count: int) -> list[str]:
    """That many agents that left, each seated on a seat of its own and gone from the short list, as an older release
    leaves them."""
    names = [store.names.next("sw", "eng", number) for number in range(1, count + 1)]
    for number, name in enumerate(names, 1):
        store.seats.occupy(f"eng-{number}@sw", name, number)
    store.seats.close_exits("sw", set(names))
    return names


def exited(store: RedisStore, names: list[str]) -> list[str]:
    return [name for name in names if store.seats.exit_of(name)]


def pointers_of_a_sweep(count: int, monkeypatch: pytest.MonkeyPatch) -> int:
    """How many seat pointers the first sweep of a swarm that minted count names reads in reads of several."""
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    store.create(SwarmConfig("sw", ".", 1, 0, state="paused"))
    store.names.mint_code("sw", "sw", ".")
    lost(store, count)
    redis: Any = store.redis
    read, mget, smembers = [0], redis.mget, redis.smembers

    def counted(keys: Any, *more: Any) -> list[str | None]:
        read[0] += sum(key.startswith(POINTER) and not key.endswith(":exit") for key in [*keys, *more])
        return mget(keys, *more)

    def members(key: str) -> set[str]:
        assert not key.endswith(SETTLED_EXITS), "every settled name"
        return smembers(key)

    monkeypatch.setattr(redis, "mget", counted)
    monkeypatch.setattr(redis, "smembers", members)
    exits.sweep(InboxStore(redis), "sw", store, dict)
    return read[0]


@pytest.mark.feature("exits-listing-pages")
def test_a_sweep_without_the_marker_reads_the_same_seat_pointers_whatever_the_counters_say(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(naming.NameRegistry, "names", lambda self, slug: pytest.fail("every name row"))
    few, many = pointers_of_a_sweep(2 * PAGE, monkeypatch), pointers_of_a_sweep(6 * PAGE, monkeypatch)
    assert PAGE <= few == many


@pytest.mark.feature("exits-listing-pages")
def test_the_listing_goes_on_where_the_last_page_ended_and_marks_its_end(store: RedisStore) -> None:
    inbox, marker = InboxStore(store.redis), store.seats.exits_listed("sw")
    store.seats.occupy("old-1@sw", "sw-eng-1", 1)
    names = ["sw-eng-1", *lost(store, 10)]
    store.seats.close_exits("sw", {"sw-eng-1"})
    found: list[list[str]] = []
    for _ in range(3):
        assert not store.redis.exists(marker)
        exits.sweep(inbox, "sw", store, dict)
        found.append(exited(store, names))
    assert found == [names[:PAGE], names[: 2 * PAGE], names]
    assert 0 < store.redis.ttl(marker) <= seats.EXITS_RELIST_S
    assert not store.redis.exists(store.seats.exits_cursor("sw"))
    assert store.seats.exits_page("sw") is None


@pytest.mark.feature("exits-listing-pages")
def test_a_listing_that_ends_in_its_first_page_keeps_no_cursor(store: RedisStore) -> None:
    names = lost(store, PAGE - 1)
    exits.sweep(InboxStore(store.redis), "sw", store, dict)
    assert exited(store, names) == names
    assert store.redis.exists(store.seats.exits_listed("sw"))
    assert not store.redis.exists(store.seats.exits_cursor("sw"))


@pytest.mark.feature("exits-listing-pages")
def test_a_cursor_lives_no_longer_than_a_marker_and_goes_with_its_swarm(store: RedisStore) -> None:
    lost(store, PAGE + 2)
    exits.sweep(InboxStore(store.redis), "sw", store, dict)
    cursor = store.seats.exits_cursor("sw")
    assert 0 < store.redis.ttl(cursor) <= seats.EXITS_RELIST_S
    store.remove("sw")
    assert not store.redis.exists(cursor)


@pytest.mark.feature("exits-listing-pages")
@pytest.mark.parametrize("failure", [StoreSilent("no answer"), StoreGone("dropped"), CallRanOut("no end after 30.0 s")])
def test_a_page_that_fails_leaves_the_short_list_swept_and_the_listing_where_it_was(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch, failure: Exception
) -> None:
    inbox = InboxStore(store.redis)
    lost(store, PAGE + 2)
    exits.sweep(inbox, "sw", store, dict)
    cursor = store.redis.get(store.seats.exits_cursor("sw"))
    late = store.names.next("sw", "eng", 9)
    store.seats.occupy("eng-9@sw", late, 9)

    def failed(slug: str) -> None:
        raise failure

    monkeypatch.setattr(store.seats, "exits_page", failed)
    lines = exits.sweep(inbox, "sw", store, dict)
    assert len(lines) == 1 and "whole listing" in lines[0]
    assert store.seats.exit_of(late)["reason"] == "exited"
    assert cursor and store.redis.get(store.seats.exits_cursor("sw")) == cursor


@pytest.mark.feature("exits-listing-pages")
def test_a_pass_that_skipped_a_world_reads_the_same_page_again(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    names = lost(store, PAGE + 2)

    def silent(self: InboxStore) -> None:
        raise StoreSilent("no answer")

    with monkeypatch.context() as patched:
        patched.setattr(InboxStore, "sweep_notes", silent)
        assert len(exits.sweep(InboxStore(store.redis), "sw", store, dict)) == 1
    assert exited(store, names) == []
    page = store.seats.exits_page("sw")
    assert page is not None and [name for name, _ in page.seats] == names[:PAGE]


@pytest.mark.feature("exits-listing-pages")
def test_a_page_leaves_out_the_names_every_world_holds_as_settled_and_keeps_their_seats(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    inbox = InboxStore(store.redis)
    lost(store, PAGE - 1)
    for _ in range(2):
        exits.sweep(inbox, "sw", store, dict)
    for key in store.seats.sweep_keys("sw"):
        store.redis.delete(key)
    settled: list[str] = []
    monkeypatch.setattr(exits, "settle", lambda inbox, name, *rest: settled.append(name))
    exits.sweep(inbox, "sw", store, dict)
    assert settled == []
    assert store.seats.unsettled_seats("sw") == []
    assert store.seats.swept_seats("sw", set()) == {f"eng-{number}@sw" for number in range(1, PAGE)}


@pytest.mark.feature("exits-listing-pages")
def test_a_world_answers_which_of_some_names_it_holds_as_settled(store: RedisStore) -> None:
    inbox = InboxStore(store.redis)
    inbox.mark_exits_settled(["sw-eng-1", "sw-eng-3"])
    assert inbox.settled_among(["sw-eng-1", "sw-eng-2", "sw-eng-3"]) == {"sw-eng-1", "sw-eng-3"}
    assert inbox.settled_among([]) == set()


@pytest.mark.feature("exits-listing-pages")
def test_the_minted_names_are_those_of_the_whole_read_and_need_no_name_row(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    names = lost(store, 3)
    assert [row["name"] for row in store.names.names("sw")] == names
    monkeypatch.setattr(NameState, "get_many", lambda *asked: pytest.fail("name rows"))
    assert store.names.minted("sw") == names
    assert store.names.minted("nobody") == []
