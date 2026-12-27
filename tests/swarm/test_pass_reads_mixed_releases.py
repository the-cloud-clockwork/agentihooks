"""The indexes of a tick pass while processes of an older release still write without them, and as a swarm goes."""

import json
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.handoff import transfers
from scripts.inbox import exits
from scripts.inbox.seats import EXITS_RELIST_S
from scripts.inbox.store import REOPENED_EXITS, REOPENED_LIFE_S, InboxStore
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig

pytestmark = pytest.mark.unit
SEAT = "eng-1@sw"


@pytest.fixture
def store() -> RedisStore:
    from tests.store_double import StoreDouble

    saved = RedisStore(StoreDouble())
    saved.create(SwarmConfig("sw", ".", 1, 0, state="paused"))
    return saved


def handed(store: RedisStore, task: str = "t1") -> dict[str, Any]:
    agent = AgentRecord("sw-eng-1", "eng", task, seat=SEAT)
    return transfers.record(store, "sw", agent, "recycle", "# Handoff", 1)


def old_attach(store: RedisStore, row: dict[str, Any], successor: str, seat: str) -> None:
    taken = {**row, "successor": successor, "seat": seat, "generation": 1, "attached_at": 2}
    store.redis.hset(store.key("sw", "transfers"), row["id"], json.dumps(taken))


def listed(store: RedisStore, seat: str) -> list[str]:
    return store.redis.zrange(store.key("sw", f"seat:{seat}", "transfers"), 0, -1)


@pytest.mark.feature("tick-pass-reads-by-index")
def test_mail_an_older_release_sent_to_a_settled_agent_is_found_by_the_next_listing(store: RedisStore) -> None:
    inbox = InboxStore(store.redis)
    store.seats.occupy(SEAT, "sw-eng-1", 1)
    for _ in range(2):
        exits.sweep(inbox, "sw", store, dict)
    late = inbox.send("sender", "sw-eng-1", "late contract")
    inbox.take_reopened(["sw-eng-1"])
    exits.sweep(inbox, "sw", store, dict)
    assert inbox.get(late.id).address == "sw-eng-1"
    marker = store.seats.exits_listed("sw")
    assert 0 < store.redis.ttl(marker) <= EXITS_RELIST_S == 900
    store.redis.pexpire(marker, 0)
    exits.sweep(inbox, "sw", store, dict)
    assert inbox.get(late.id).address == SEAT


@pytest.mark.feature("tick-pass-reads-by-index")
def test_an_agent_an_older_release_seated_and_lost_between_sweeps_is_found_by_the_next_listing(
    store: RedisStore,
) -> None:
    inbox = InboxStore(store.redis)
    exits.sweep(inbox, "sw", store, dict)
    store.seats.occupy(SEAT, "sw-eng-1", 1)
    store.seats.close_exits("sw", {"sw-eng-1"})
    exits.sweep(inbox, "sw", store, dict)
    assert store.seats.exit_of("sw-eng-1") == {}
    store.redis.pexpire(store.seats.exits_listed("sw"), 0)
    exits.sweep(inbox, "sw", store, dict)
    assert store.seats.exit_of("sw-eng-1")["reason"] == "exited"


@pytest.mark.feature("tick-pass-reads-by-index")
def test_a_restore_makes_the_next_sweep_list_every_name(store: RedisStore) -> None:
    store.seats.occupy(SEAT, "sw-eng-1", 1)
    exits.sweep(InboxStore(store.redis), "sw", store, dict)
    assert store.seats.exits_page("sw") is None
    store.redis.set(store.seats.exits_cursor("sw"), 7)
    store.restore("sw", json.loads(json.dumps(store.export("sw"))))
    page = store.seats.exits_page("sw")
    assert page is not None and page.seats == [("sw-eng-1", SEAT)]


@pytest.mark.feature("tick-pass-reads-by-index")
def test_a_sweep_cut_off_before_it_marks_its_listing_has_kept_the_seats(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    def killed(slug: str, unsettled: set[str], after: int) -> None:
        raise KeyboardInterrupt

    store.seats.occupy(SEAT, "sw-eng-1", 1)
    monkeypatch.setattr(store.seats, "list_exits", killed)
    with pytest.raises(KeyboardInterrupt):
        exits.sweep(InboxStore(store.redis), "sw", store, dict)
    assert store.seats.swept_seats("sw", set()) == {SEAT}
    assert store.seats.exits_page("sw") is not None


@pytest.mark.feature("tick-pass-reads-by-index")
@pytest.mark.parametrize("seat", [SEAT, "eng-2@sw"])
def test_a_launch_an_older_release_attached_hands_its_transfer_back_when_released(store: RedisStore, seat: str) -> None:
    row = handed(store)
    old_attach(store, row, "sw-eng-2", seat)
    transfers.detach(store, "sw", SimpleNamespace(name="sw-eng-2", task="t1"))
    assert transfers.get(store, "sw", row["id"])["successor"] == ""
    taken = transfers.attach(store, "sw", AgentRecord("sw-eng-3", "eng", "t1", seat=SEAT))
    assert taken is not None and (taken["id"], taken["successor"]) == (row["id"], "sw-eng-3")


@pytest.mark.feature("tick-pass-reads-by-index")
def test_a_failed_launch_an_older_release_attached_leaves_a_transfer_to_retry(store: RedisStore) -> None:
    row = handed(store)
    old_attach(store, row, "sw-eng-2", SEAT)
    transfers.failed(store, "sw", AgentRecord("sw-eng-2", "eng", "t1", seat=SEAT))
    assert transfers.get(store, "sw", row["id"])["binding"]["state"] == "absent"
    taken = transfers.attach(store, "sw", AgentRecord("sw-eng-3", "eng", "t1", seat=SEAT))
    assert taken is not None and taken["retry_of"] == row["id"]


@pytest.mark.feature("tick-pass-reads-by-index")
def test_a_transfer_attached_while_it_is_indexed_is_listed_under_its_new_seat_alone(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    row = handed(store)
    for index in store.redis.keys(store.key("sw", "*", "transfers")):
        store.redis.delete(index)
    place, seen = transfers._place, []

    def raced(pipe: Any, store: RedisStore, slug: str, found: dict[str, Any]) -> None:
        if not seen:
            old_attach(store, row, "sw-eng-2", "eng-2@sw")
        seen.append(found["seat"])
        place(pipe, store, slug, found)

    monkeypatch.setattr(transfers, "_place", raced)
    transfers.recent(store, "sw", 1)
    assert seen == [SEAT, "eng-2@sw"]
    assert (listed(store, SEAT), listed(store, "eng-2@sw")) == ([], [row["id"]])


@pytest.mark.feature("tick-pass-reads-by-index")
def test_removing_a_swarm_drops_what_the_sweep_kept_of_it(store: RedisStore) -> None:
    inbox = InboxStore(store.redis)
    store.seats.occupy(SEAT, "sw-eng-1", 1)
    exits.sweep(inbox, "sw", store, dict)
    for address in ("sw-eng-1", "other-eng-1"):
        inbox.send("sender", address, "note")
    assert len(store.redis.keys(f"{store.seats.seat_index('sw')}:*")) == 3
    store.remove("sw")
    assert store.redis.keys(f"{store.seats.seat_index('sw')}:*") == []
    assert inbox.reopened_exits() == {"other-eng-1"}


@pytest.mark.feature("tick-pass-reads-by-index")
def test_the_names_mail_reached_end_a_day_after_the_first(store: RedisStore) -> None:
    inbox = InboxStore(store.redis)
    noted = inbox.key(REOPENED_EXITS)
    inbox.send("sender", "gone-eng-1", "note")
    assert 0 < store.redis.ttl(noted) <= REOPENED_LIFE_S
    store.redis.expire(noted, 10)
    inbox.send("sender", "gone-eng-2", "note")
    assert 0 < store.redis.ttl(noted) <= 10
