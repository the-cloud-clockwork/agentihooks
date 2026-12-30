"""A message that changes at every try of the exits sweep waits for the next sweep, and the sweep goes on without it."""

from collections.abc import Callable
from typing import Any

import pytest

from scripts.hive import auth, handoff_order, scope
from scripts.inbox import exits, outbox, wake
from scripts.inbox.store import MOVE_ATTEMPTS, InboxError, InboxStore
from scripts.storage.errors import Changed
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig

pytestmark = pytest.mark.unit
SEAT = "eng-1@sw"
WRITES = ("_try_redirect", "_try_move", "_try_move_world")
Fleet = tuple[RedisStore, InboxStore]


@pytest.fixture
def fleet(monkeypatch: pytest.MonkeyPatch) -> Fleet:
    from tests.store_double import StoreDouble

    monkeypatch.setattr(scope, "member", lambda: "")
    redis: Any = StoreDouble()
    store = RedisStore(redis)
    store.create(SwarmConfig("sw", "/repo", 50, 0))
    redis.hset(f"{auth.PREFIX}:member:m1", mapping={"name": "m1", "ledger": "digest"})
    redis.sadd(auth.INDEX, "m1")
    return store, InboxStore(redis)


def seated(store: RedisStore, seat: str, lane: str = "eng", hive: str = "", task: str = "") -> str:
    name: str = store.next_name("sw", lane)
    store.start_execution("sw", AgentRecord(name, lane, task, seat=seat, hive=hive), "")
    store.seats.occupy(seat, name, 1)
    return name


def left(store: RedisStore, seat: str, lane: str = "eng") -> str:
    name = seated(store, seat, lane)
    store.drop_agent("sw", name)
    return name


def fail_writes(patched: pytest.MonkeyPatch, item_id: str, error: Exception) -> list[str]:
    """Every try to write that message raises error; the tries are returned."""
    tries: list[str] = []

    def failing(name: str) -> Callable[..., Any]:
        write = getattr(InboxStore, name)

        def attempt(inbox: InboxStore, written: str, *args: Any, **kwargs: Any) -> Any:
            if written == item_id:
                tries.append(name)
                raise error
            return write(inbox, written, *args, **kwargs)

        return attempt

    for name in WRITES:
        patched.setattr(InboxStore, name, failing(name))
    return tries


def found(inbox: InboxStore, item_id: str) -> tuple[str, str, str]:
    """The hive, address and state of the message."""
    [world] = [world for world in inbox.worlds() if world.redis.exists(world.key("item", item_id))]
    item = world.get(item_id)
    return world.world, item.address, item.state


@pytest.mark.feature("exits-sweep-moved-message")
def test_one_of_three_messages_that_keeps_moving_waits_for_the_next_sweep(
    fleet: Fleet, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    store, inbox = fleet
    seats = [f"eng-{number}@sw" for number in (1, 2, 3)]
    gone = [left(store, seat) for seat in seats]
    items = [inbox.send("sender", name, "contract").id for name in gone]
    with monkeypatch.context() as patched:
        tries = fail_writes(patched, items[1], Changed())
        assert exits.sweep(inbox, "sw", store, dict) == []
        assert [inbox.get(item).address for item in items] == [seats[0], gone[1], seats[2]]
        assert tries == ["_try_redirect"] * MOVE_ATTEMPTS
        lines = capsys.readouterr().err.splitlines()
        assert [line for line in lines if items[1] in line] == lines
        assert len(lines) == 1
        assert exits.sweep(inbox, "sw", store, dict) == []
        assert [name for name, _ in store.seats.unsettled_seats("sw")] == [gone[1]]
        assert not inbox.settled_among([gone[1]])
    assert exits.sweep(inbox, "sw", store, dict) == []
    assert [inbox.get(item).address for item in items] == seats
    exits.sweep(inbox, "sw", store, dict)
    assert store.seats.unsettled_seats("sw") == []


def taken_at_its_seat(store: RedisStore, inbox: InboxStore) -> list[str]:
    name = seated(store, SEAT)
    items = [inbox.send("sender", SEAT, "contract").id for _ in range(2)]
    for item in items:
        inbox.deliver(item, name)
    store.drop_agent("sw", name)
    return items


def information_at_its_name(store: RedisStore, inbox: InboxStore) -> list[str]:
    name = left(store, SEAT)
    return [inbox.send("sender", name, "for your information", fyi=True).id for _ in range(2)]


def notices_at_its_seat(store: RedisStore, inbox: InboxStore) -> list[str]:
    left(store, SEAT)
    return [inbox.send(exits.BY, SEAT, "push and hand off", ref="sw:overrun:now").id for _ in range(2)]


def orders_a_master_left(store: RedisStore, inbox: InboxStore) -> list[str]:
    left(store, "master@sw", "master")
    order = handoff_order.LEAVE.format(hive="m1", slug="sw")
    return [inbox.send(handoff_order.SENDER, "master@sw", order).id for _ in range(2)]


def mail_of_an_earlier_task(store: RedisStore, inbox: InboxStore) -> list[str]:
    seated(store, SEAT, task="now")
    return [inbox.send("sender", SEAT, "contract", task="earlier").id for _ in range(2)]


def mail_of_a_closed_seat(store: RedisStore, inbox: InboxStore) -> list[str]:
    left(store, "ci-1@sw", "ci")
    return [inbox.send("sender", "ci-1@sw", "contract").id for _ in range(2)]


def mail_for_another_hive(store: RedisStore, inbox: InboxStore) -> list[str]:
    items = [inbox.send("sender", SEAT, "contract").id for _ in range(2)]
    seated(store, SEAT, hive="m1")
    return items


@pytest.mark.feature("exits-sweep-moved-message")
@pytest.mark.parametrize(
    ("mail", "settled"),
    [
        (taken_at_its_seat, ("", SEAT, "pending")),
        (information_at_its_name, ("", "", "done")),
        (notices_at_its_seat, ("", SEAT, "done")),
        (orders_a_master_left, ("", "master@sw", "done")),
        (mail_of_an_earlier_task, ("", SEAT, "cancelled")),
        (mail_of_a_closed_seat, ("", "ci-1@sw", "cancelled")),
        (mail_for_another_hive, ("m1", SEAT, "pending")),
    ],
)
def test_every_step_of_the_sweep_leaves_a_moving_message_and_settles_the_other(
    fleet: Fleet,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    mail: Callable[[RedisStore, InboxStore], list[str]],
    settled: tuple[str, str, str],
) -> None:
    store, inbox = fleet
    moving, other = mail(store, inbox)
    before = found(inbox, moving)
    world, address, state = settled
    expected = (world, address or before[1], state)
    with monkeypatch.context() as patched:
        tries = fail_writes(patched, moving, Changed())
        for _ in range(2):
            assert exits.sweep(inbox, "sw", store, dict) == []
    assert tries
    assert (found(inbox, moving), found(inbox, other)) == (before, expected)
    assert moving in capsys.readouterr().err
    assert exits.sweep(inbox, "sw", store, dict) == []
    assert found(inbox, moving) == expected


@pytest.mark.feature("exits-sweep-moved-message")
def test_a_raised_copy_that_keeps_moving_ends_neither_the_sweep_nor_the_notice_to_the_sender(
    fleet: Fleet, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    store, inbox = fleet
    [item, _] = mail_of_a_closed_seat(store, inbox)
    raised = inbox.send(wake.BY, "somebody", "still unread", ref=f"{wake.ESCALATION}{item}").id
    inbox.note(item, wake.TO_MASTER, wake.BY, wake.raised_note("somebody", raised), 1)
    fail_writes(monkeypatch, raised, Changed())
    assert exits.sweep(inbox, "sw", store, dict) == []
    assert (inbox.get(item).state, inbox.get(raised).state) == ("cancelled", "pending")
    assert any(item in notice.text for notice in inbox.inbox("sender"))
    assert raised in capsys.readouterr().err


@pytest.mark.feature("exits-sweep-moved-message")
def test_any_other_refusal_of_a_message_still_ends_the_sweep(fleet: Fleet, monkeypatch: pytest.MonkeyPatch) -> None:
    store, inbox = fleet
    item = inbox.send("sender", left(store, SEAT), "contract").id
    fail_writes(monkeypatch, item, InboxError("no such address"))
    with pytest.raises(InboxError, match="^no such address$"):
        exits.sweep(inbox, "sw", store, dict)


@pytest.mark.feature("exits-sweep-moved-message")
def test_a_command_that_moves_a_moving_message_is_refused_and_not_queued(
    fleet: Fleet, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, inbox = fleet
    item = inbox.send("sender", "somebody", "contract").id
    fail_writes(monkeypatch, item, Changed())

    def handed_over(store: InboxStore, entry: dict[str, Any]) -> dict[str, Any]:
        store.redirect(entry["item"], "somebody", SEAT, "handed over")
        return entry

    with pytest.raises(InboxError, match=f"^message {item} changed meanwhile; run the command again$"):
        outbox.submit(inbox, {"item": item, "op": "reply"}, handed_over)
    assert not outbox.waiting()


@pytest.mark.feature("exits-sweep-moved-message")
def test_the_registered_check_fails_once_a_moving_message_ends_the_sweep_or_is_lost(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from contextlib import nullcontext

    from scripts.feature_checks import exits_moved_message
    from scripts.swarm import fresh_proof

    check = exits_moved_message.left_for_the_next
    assert fresh_proof.CHECKS["exits-moved-message"] is check
    assert check()
    monkeypatch.setattr(exits, "_left_when_moving", nullcontext)
    assert not check()
