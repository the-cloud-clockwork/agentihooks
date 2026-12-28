"""The exits sweep reads the histories of a seat's open messages together and passes over events noted in them."""

from collections.abc import Iterable
from typing import Any

import pytest

from scripts.feature_checks import sweep_histories
from scripts.inbox import exits, wake
from scripts.inbox.store import InboxStore, Item, last_taker
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig

pytestmark = pytest.mark.unit
SLAVE = "slave@sw"
ENG = "eng-1@sw"
MASTER = "master@sw"
Swarm = tuple[Any, RedisStore, InboxStore]


@pytest.fixture
def swarm() -> Swarm:
    from tests.store_double import StoreDouble

    redis: Any = StoreDouble()
    store = RedisStore(redis)
    store.create(SwarmConfig("sw", "/repo", 1, 0))
    return redis, store, InboxStore(redis)


def seated(store: RedisStore, seat: str, lane: str, task: str = "") -> str:
    name: str = store.next_name("sw", lane)
    store.put_agent("sw", AgentRecord(name, lane, task or lane, seat=seat, state="working"))
    store.seats.occupy(seat, name, 1)
    return name


def take(inbox: InboxStore, seat: str, name: str, task: str = "") -> str:
    """A message at the seat that name got and confirmed."""
    item = inbox.send("sender", seat, "contract", task=task)
    inbox.deliver(item.id, name)
    inbox.confirm(item.id, name)
    return item.id


def note(inbox: InboxStore, item: str, event: str = wake.TO_MASTER) -> None:
    assert inbox.note(item, event, exits.BY, wake.raised_note(MASTER, "other"), 2)


def kept_open(inbox: InboxStore, store: RedisStore, kind: str, count: int) -> list[str]:
    """That many open messages a sweep looks at and leaves as they are."""
    if kind == "notices of the live slave":
        seated(store, SLAVE, "slave")
        crons = InboxStore(inbox.redis, scheduler_cron=True, keep_seat=True)
        return [crons.send("seat crons", SLAVE, f"check {number}").id for number in range(count)]
    if kind == "mail the live slave took":
        name = seated(store, SLAVE, "slave")
        return [take(inbox, SLAVE, name) for _ in range(count)]
    name = seated(store, ENG, "eng", "t2")
    return [take(inbox, ENG, name, task="t1") for _ in range(count)]


@pytest.mark.feature("exits-sweep-batched-histories")
@pytest.mark.parametrize(
    "kind", ["notices of the live slave", "mail the live slave took", "old task mail the live engineer took"]
)
def test_a_sweep_asks_the_store_as_often_for_one_open_message_as_for_many(kind: str) -> None:
    from tests.store_double import StoreDouble

    asked: list[int] = []
    for count in (1, 12):
        redis: Any = StoreDouble()
        store, inbox = RedisStore(redis), InboxStore(redis)
        store.create(SwarmConfig("sw", "/repo", 1, 0))
        items = kept_open(inbox, store, kind, count)
        states = [inbox.get(item).state for item in items]
        exits.sweep(inbox, "sw", store, dict)
        before = redis.server.requests
        exits.sweep(inbox, "sw", store, dict)
        asked.append(redis.server.requests - before)
        assert [inbox.get(item).state for item in items] == states
    assert asked[0] == asked[1]


@pytest.mark.feature("exits-sweep-batched-histories")
def test_settling_a_gone_slave_asks_as_often_for_one_message_of_the_next_slave_as_for_many() -> None:
    from tests.store_double import StoreDouble

    asked: list[int] = []
    for count in (1, 12):
        redis: Any = StoreDouble()
        store, inbox = RedisStore(redis), InboxStore(redis)
        store.create(SwarmConfig("sw", "/repo", 1, 0))
        gone = seated(store, SLAVE, "slave")
        store.drop_agent("sw", gone)
        following = seated(store, SLAVE, "slave")
        items = [take(inbox, SLAVE, following) for _ in range(count)]
        pending = [inbox.send("sender", SLAVE, "waits").id for _ in range(count)]
        before = redis.server.requests
        exits.settle(inbox, gone, "", "stopped")
        asked.append(redis.server.requests - before)
        assert {inbox.get(item).state for item in items} == {"confirmed"}
        assert {inbox.get(item).state for item in pending} == {"pending"}
    assert asked[0] == asked[1]


@pytest.mark.feature("exits-sweep-batched-histories")
def test_a_sweep_settles_a_message_escalated_after_it_was_read_and_the_ones_after_it(swarm: Swarm) -> None:
    _, store, inbox = swarm
    gone = seated(store, SLAVE, "slave")
    items = [take(inbox, SLAVE, gone) for _ in range(3)]
    note(inbox, items[0])
    store.drop_agent("sw", gone)
    seated(store, SLAVE, "slave")
    assert exits.sweep(inbox, "sw", store, dict) == []
    assert [(inbox.get(item).address, inbox.get(item).state) for item in items] == [(SLAVE, "pending")] * 3


@pytest.mark.feature("exits-sweep-batched-histories")
def test_a_sweep_withdraws_old_task_mail_nobody_took_that_a_wake_was_noted_on(swarm: Swarm) -> None:
    _, store, inbox = swarm
    seated(store, ENG, "eng", "t2")
    item = inbox.send("sender", ENG, "contract", task="t1").id
    note(inbox, item, wake.WOKEN)
    exits.sweep(inbox, "sw", store, dict)
    assert inbox.get(item).state == "cancelled"


@pytest.mark.feature("exits-sweep-batched-histories")
def test_a_sweep_returns_the_mail_of_several_gone_takers_once_their_exits_are_known(swarm: Swarm) -> None:
    _, store, inbox = swarm
    items: list[str] = []
    for _ in range(2):
        gone = seated(store, SLAVE, "slave")
        items.append(take(inbox, SLAVE, gone))
        store.drop_agent("sw", gone)
        inbox.seats.record_exit(gone, SLAVE, "stopped")
    live = seated(store, SLAVE, "slave")
    items.append(take(inbox, SLAVE, live))
    exits._settle_seat_notices(inbox, inbox.open_items_of([SLAVE]), {live})
    assert [inbox.get(item).state for item in items] == ["pending", "pending", "confirmed"]


@pytest.mark.feature("exits-sweep-batched-histories")
def test_a_sweep_leaves_the_mail_a_gone_master_took_to_the_master_seat(swarm: Swarm) -> None:
    _, store, inbox = swarm
    gone = seated(store, MASTER, "master")
    item = take(inbox, MASTER, gone)
    inbox.seats.record_exit(gone, MASTER, "stopped")
    store.drop_agent("sw", gone)
    before = inbox.history(item)
    exits._settle_seat_notices(inbox, inbox.open_items_of([inbox.get(item).address]), set())
    assert inbox.get(item).state == "confirmed"
    assert inbox.history(item) == before


@pytest.mark.feature("exits-sweep-batched-histories")
def test_a_sweep_does_not_return_again_the_mail_of_a_gone_taker_that_waits(swarm: Swarm) -> None:
    _, store, inbox = swarm
    gone = seated(store, SLAVE, "slave")
    item = take(inbox, SLAVE, gone)
    inbox.seats.record_exit(gone, SLAVE, "stopped")
    store.drop_agent("sw", gone)
    exits._settle_seat_notices(inbox, inbox.open_items_of([SLAVE]), set())
    returned = inbox.history(item)
    assert inbox.get(item).state == "pending"
    exits._settle_seat_notices(inbox, inbox.open_items_of([SLAVE]), set())
    assert inbox.history(item) == returned


@pytest.mark.feature("exits-sweep-batched-histories")
def test_a_notice_the_next_slave_takes_while_the_old_one_is_settled_stays_open(
    swarm: Swarm, monkeypatch: pytest.MonkeyPatch
) -> None:
    redis, store, inbox = swarm
    gone = seated(store, SLAVE, "slave")
    crons = InboxStore(redis, scheduler_cron=True, keep_seat=True)
    item = crons.send("seat crons", SLAVE, "email due check").id
    inbox.deliver(item, gone)
    store.drop_agent("sw", gone)
    following = seated(store, SLAVE, "slave")
    read = inbox.histories
    raced: list[str] = []

    def taken_after_the_first_read(ids: list[str]) -> dict[str, list[dict[str, Any]]]:
        found = read(ids)
        if not raced:
            raced.append(item)
            inbox.requeue(item, exits.BY, "not confirmed")
            inbox.deliver(item, following)
        return found

    monkeypatch.setattr(inbox, "histories", taken_after_the_first_read)
    exits.settle(inbox, gone, "", "stopped")
    assert raced == [item]
    assert inbox.get(item).state == "delivered"


@pytest.mark.feature("exits-sweep-batched-histories")
@pytest.mark.parametrize("receiver", ["taker", "other"])
def test_a_redirect_from_its_receiver_passes_over_an_event_noted_since(swarm: Swarm, receiver: str) -> None:
    _, store, inbox = swarm
    name = seated(store, ENG, "eng")
    item = take(inbox, ENG, name)
    note(inbox, item)
    moved = inbox.redirect(item, exits.BY, ENG, "back", ENG, name if receiver == "taker" else "other")
    assert (moved is not None) == (receiver == "taker")
    assert inbox.get(item).state == ("pending" if receiver == "taker" else "confirmed")


@pytest.mark.feature("exits-sweep-batched-histories")
@pytest.mark.parametrize("receiver", ["taker", "other"])
def test_a_return_to_the_pool_passes_over_an_event_noted_since(swarm: Swarm, receiver: str) -> None:
    _, store, inbox = swarm
    seated(store, "master-2@sw", "master")
    seated(store, MASTER, "master")
    item = inbox.send("swarm", MASTER, "work")
    held = inbox.get(item.id).address
    taker = inbox.seats.occupant(held).occupant
    inbox.deliver(item.id, taker)
    note(inbox, item.id)
    returned = inbox.return_to_pool(item.id, held, taker if receiver == "taker" else "other")
    assert (returned is not None) == (receiver == "taker")


@pytest.mark.feature("exits-sweep-batched-histories")
@pytest.mark.parametrize(
    ("states", "expected"),
    [
        ([], ""),
        (["pending", None], ""),
        (["delivered", None], "by-0"),
        (["delivered", "read", "confirmed", None], "by-1"),
        (["read", "pending", "delivered"], "by-2"),
    ],
)
def test_the_last_taker_is_the_newest_who_got_or_read_the_message(states: list[str | None], expected: str) -> None:
    entries = [
        {"by": f"by-{at}", **({"state": state} if state else {"event": wake.WOKEN})} for at, state in enumerate(states)
    ]
    assert last_taker(entries) == expected


@pytest.mark.feature("exits-sweep-batched-histories")
def test_the_registered_check_fails_once_histories_are_read_alone_or_a_receiver_is_lost(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.inbox import store as inbox_store
    from scripts.swarm import fresh_proof

    check = sweep_histories.past_events
    assert fresh_proof.CHECKS["sweep-histories-past-events"] is check
    assert check()

    def alone(inbox: InboxStore, items: Iterable[Item]) -> dict[str, str]:
        return {item.id: last_taker(inbox.histories([item.id])[item.id]) for item in items}

    def nobody(entries: list[dict[str, Any]]) -> str:
        return ""

    with monkeypatch.context() as patched:
        patched.setattr(exits, "_takers", alone)
        assert not check()
    monkeypatch.setattr(inbox_store, "last_taker", nobody)
    assert not check()


@pytest.mark.feature("exits-sweep-batched-histories")
@pytest.mark.parametrize("found", [(sweep_histories.NAME, ""), ("", sweep_histories.NAME)])
def test_the_registered_check_fails_once_a_redirect_or_a_return_alone_loses_the_receiver(
    monkeypatch: pytest.MonkeyPatch, found: tuple[str, str]
) -> None:
    from scripts.inbox import store as inbox_store

    answers = iter(found)

    def one_of_two(entries: list[dict[str, Any]]) -> str:
        return next(answers)

    monkeypatch.setattr(inbox_store, "last_taker", one_of_two)
    assert not sweep_histories._moved()
