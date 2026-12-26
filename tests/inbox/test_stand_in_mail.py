"""While another master stands in for the front door, every cron and item for the front door seat or its slave seat
reaches the acting pair; with no stand in all of it goes where it always did."""

import asyncio
import socket
from importlib import import_module
from pathlib import Path
from typing import Any

import pytest

from scripts.inbox.record_commands import READS
from scripts.inbox.store import InboxStore, Item
from scripts.scheduler import commands
from scripts.scheduler.slots import InboxSlot
from scripts.swarm import quota_notice, seat_crons
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from scripts.swarm_v2 import slave_seats, stand_in
from scripts.tick import registry

pytestmark = pytest.mark.unit

SLUG = "sw"
FRONT, SLAVE = "master@sw", "slave@sw"
SECOND, SECOND_SLAVE = "master-2@sw", "slave-2@sw"
THIRD = "master-3@sw"
ONE, TWO, THREE = "master@abcdef-0011", "master@abcdef-0012", "master@abcdef-0013"
HOME_SLAVE, SLAVE_TWO = "slave@abcdef-0001", "slave@abcdef-0002"
WORKER = "eng@abcdef-0007"
SEATS = (FRONT, SLAVE, SECOND, SECOND_SLAVE, THIRD)
T0 = 1_800_000_000.0
BY_HAND = [
    ("by hand at the master", "4,34 * * * *", "master@323133-0991", FRONT, SECOND_SLAVE),
    ("by hand at the slave", "6,36 * * * *", "master@323133-0991", SLAVE, SECOND_SLAVE),
]
STANDING = [
    (
        cron.name,
        cron.expression,
        seat_crons.SAFETY_OWNER if cron.master else seat_crons.OWNER,
        FRONT if cron.master else SLAVE,
        SECOND if cron.master else SECOND_SLAVE,
    )
    for cron in seat_crons.CRONS
]
ON_JOIN = seat_crons.on_join
FRAME = {"multi", "exec"}


@pytest.fixture
def swarm() -> RedisStore:
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    store.create(SwarmConfig(SLUG, "/repo", max_eng=1, max_ci=1))
    for seat, name, lane in (
        (FRONT, ONE, "master"),
        (SECOND, TWO, "master"),
        (THIRD, THREE, "master"),
        (SLAVE, HOME_SLAVE, "slave"),
        (SECOND_SLAVE, SLAVE_TWO, "slave"),
    ):
        store.put_agent(SLUG, AgentRecord(name, lane, lane, seat=seat, state="working"))
        store.seats.occupy(seat, name, at=1)
    return store


def opened(swarm: RedisStore) -> None:
    assert stand_in.open_record(swarm.redis, SLUG, 0, stand_in.Candidate(SECOND, "spare"), "root", "root is silent", 1)


def without_slave_two(swarm: RedisStore) -> None:
    swarm.put_agent(SLUG, AgentRecord(SLAVE_TWO, "slave", "slave", seat=SECOND_SLAVE, state="finished"))


def held(swarm: RedisStore) -> dict[str, list[str]]:
    """The open items of each seat that holds any."""
    inbox = InboxStore(swarm.redis)
    found = {seat: [item.id for item in inbox.open_items(seat)] for seat in SEATS}
    return {seat: ids for seat, ids in found.items() if ids}


def fired(swarm: RedisStore, expression: str, owner: str, seat: str) -> dict[str, int]:
    """How many items each seat holds after two passes over one due slot of a cron aimed at seat."""
    on = seat_crons.document(swarm, SLUG)
    made = commands.add_cron(on, owner, InboxSlot(seat), "a duty", expression=expression, now=T0)
    for later in (1, 2):
        seat_crons.fire(swarm, SLUG, made["due"] + later)
    return {seat: len(ids) for seat, ids in held(swarm).items()}


@pytest.mark.feature("stand-in-seat-mail")
@pytest.mark.parametrize(("name", "expression", "owner", "seat", "receiver"), [*STANDING, *BY_HAND])
def test_each_cron_of_the_front_door_pair_fires_once_into_the_acting_pair(
    swarm: RedisStore, name: str, expression: str, owner: str, seat: str, receiver: str
) -> None:
    opened(swarm)
    assert fired(swarm, expression, owner, seat) == {receiver: 1}, name


@pytest.mark.feature("stand-in-seat-mail")
@pytest.mark.parametrize(("name", "expression", "owner", "seat", "receiver"), [*STANDING, *BY_HAND])
def test_without_a_slave_two_each_cron_reaches_master_two(
    swarm: RedisStore, name: str, expression: str, owner: str, seat: str, receiver: str
) -> None:
    opened(swarm)
    without_slave_two(swarm)
    assert fired(swarm, expression, owner, seat) == {SECOND: 1}, name


@pytest.mark.feature("stand-in-seat-mail")
@pytest.mark.parametrize(("name", "expression", "owner", "seat", "receiver"), [*STANDING, *BY_HAND])
def test_with_no_stand_in_each_cron_stays_with_the_front_door_pair(
    swarm: RedisStore, name: str, expression: str, owner: str, seat: str, receiver: str
) -> None:
    home = FRONT if receiver == SECOND else SLAVE
    assert fired(swarm, expression, owner, seat) == {home: 1}, name


SENT = [
    ("operator", FRONT, "", FRONT, SECOND),
    ("operator", SLAVE, "", SLAVE, SECOND_SLAVE),
    ("swarm", FRONT, "inbox-escalation:unread", FRONT, SECOND),
    ("swarm", SLAVE, "", SLAVE, SECOND_SLAVE),
    (WORKER, FRONT, "", SLAVE, SECOND_SLAVE),
    (WORKER, SLAVE, "", SLAVE, SECOND_SLAVE),
    (WORKER, ONE, "", SLAVE, SECOND_SLAVE),
    (WORKER, HOME_SLAVE, "", HOME_SLAVE, SECOND_SLAVE),
    (THREE, FRONT, "", "", SECOND),
    (THREE, SLAVE, "", SLAVE, SECOND_SLAVE),
    (SLAVE_TWO, FRONT, "", "", SECOND),
    (SLAVE_TWO, SLAVE, "", SLAVE, SECOND_SLAVE),
]


@pytest.mark.feature("stand-in-seat-mail")
@pytest.mark.parametrize(("sender", "address", "ref", "home", "receiver"), SENT)
def test_every_sender_reaches_the_acting_pair_and_the_history_names_the_seat_it_wrote_to(
    swarm: RedisStore, sender: str, address: str, ref: str, home: str, receiver: str
) -> None:
    opened(swarm)
    item = InboxStore(swarm.redis).send(sender, address, "a question", ref=ref)
    assert (item.address, item.state, item.sender, item.ref) == (receiver, "pending", sender, ref)
    meant = SLAVE if address in (SLAVE, HOME_SLAVE) else FRONT
    first = InboxStore(swarm.redis).history(item.id)[0]
    assert (first["state"], first["by"]) == ("pending", sender)
    assert first["reason"] == f"{receiver} stands in for {meant}"


@pytest.mark.feature("stand-in-seat-mail")
@pytest.mark.parametrize(("sender", "address", "ref", "home", "receiver"), SENT)
def test_without_a_slave_two_every_item_reaches_master_two(
    swarm: RedisStore, sender: str, address: str, ref: str, home: str, receiver: str
) -> None:
    opened(swarm)
    without_slave_two(swarm)
    assert InboxStore(swarm.redis).send(sender, address, "a question", ref=ref).address == SECOND


@pytest.mark.feature("stand-in-seat-mail")
@pytest.mark.parametrize(("sender", "address", "ref", "home", "receiver"), [row for row in SENT if row[3]])
def test_with_no_stand_in_every_item_goes_where_it_always_did(
    swarm: RedisStore, sender: str, address: str, ref: str, home: str, receiver: str
) -> None:
    inbox = InboxStore(swarm.redis)
    item = inbox.send(sender, address, "a question", ref=ref)
    assert item.address == home
    assert inbox.history(item.id)[0]["reason"] == ""


@pytest.mark.feature("stand-in-seat-mail")
@pytest.mark.parametrize("address", [SECOND, SECOND_SLAVE, THIRD, "eng-1@sw", THREE])
def test_an_item_for_any_other_seat_keeps_its_way_while_a_stand_in_acts(swarm: RedisStore, address: str) -> None:
    inbox = InboxStore(swarm.redis)
    before = inbox.send("operator", address, "a question")
    opened(swarm)
    after = inbox.send("operator", address, "a question")
    assert after.address == before.address
    assert inbox.history(after.id)[0]["reason"] == ""


@pytest.mark.feature("stand-in-seat-mail")
def test_a_quota_order_to_the_session_of_the_front_door_never_reaches_the_master_that_stands_in(
    swarm: RedisStore,
) -> None:
    opened(swarm)
    item = InboxStore(swarm.redis).send("swarm", ONE, quota_notice.HURRY, ref="quota:0a1b2c3d:{}")
    assert item.address == SLAVE


@pytest.mark.feature("stand-in-seat-mail")
@pytest.mark.parametrize("sender", [TWO, SLAVE_TWO, SECOND])
def test_a_note_of_the_acting_pair_for_the_front_door_waits_at_its_seat(swarm: RedisStore, sender: str) -> None:
    opened(swarm)
    inbox = InboxStore(swarm.redis)
    note = inbox.send(sender, FRONT, "the duties are yours again", ref=f"{stand_in.NOTE}1")
    assert note.address == FRONT
    assert stand_in.take_mail(swarm, SLUG) == []
    assert inbox.pool.distribute_all() == []
    assert held(swarm) == {FRONT: [note.id]}
    assert [item.id for item in inbox.pending_mail(ONE)] == [note.id]


@pytest.mark.feature("stand-in-seat-mail")
def test_only_the_acting_pair_leaves_a_note_for_the_front_door(swarm: RedisStore) -> None:
    opened(swarm)
    for sender in (WORKER, THREE):
        assert InboxStore(swarm.redis).send(sender, FRONT, "a note", ref=f"{stand_in.NOTE}1").address != FRONT


def waiting(swarm: RedisStore, monkeypatch: pytest.MonkeyPatch) -> dict[str, Item]:
    """Open mail of the front door pair of every kind: pending, taken, read, still in the master pool, sent to the
    slave session itself, and a cron's."""
    inbox = InboxStore(swarm.redis, session_id="lost")
    found = {
        "pending": inbox.send("operator", FRONT, "a pending question"),
        "taken": inbox.send("operator", FRONT, "a taken question"),
        "read": inbox.send("operator", SLAVE, "a read question"),
        "work": inbox.send(WORKER, FRONT, "a report", ref="scheduled:work"),
        "session": inbox.send(WORKER, HOME_SLAVE, "an answer to the slave"),
        "cron": InboxStore(swarm.redis, scheduler_cron=True).send(seat_crons.OWNER, SLAVE, "a duty"),
    }
    with monkeypatch.context() as patched:
        patched.setattr(inbox.pool, "distribute", lambda slug: [])
        found["pooled"] = inbox.send(THREE, FRONT, "a word between masters")
    assert inbox.deliver(found["taken"].id, ONE) is not None
    inbox.deliver(found["read"].id, HOME_SLAVE)
    inbox.read(found["read"].id, HOME_SLAVE)
    return found


@pytest.mark.feature("stand-in-seat-mail")
def test_the_open_items_of_the_front_door_pair_move_once_with_id_sender_ref_and_history(
    swarm: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    inbox = InboxStore(swarm.redis)
    sent = waiting(swarm, monkeypatch)
    closed = inbox.send("operator", FRONT, "a settled question")
    inbox.close(closed.id, ONE, "done", "answered")
    before = {item.id: inbox.history(item.id) for item in sent.values()}
    opened(swarm)

    assert sorted(stand_in.take_mail(swarm, SLUG)) == sorted(before)
    for kind, item in sent.items():
        moved, meant = inbox.get(item.id), SLAVE if kind in ("read", "work", "session", "cron") else FRONT
        receiver = SECOND if meant == FRONT else SECOND_SLAVE
        assert (moved.address, moved.state) == (receiver, "pending"), kind
        kept = ("id", "sender", "text", "ref", "created_at", "scheduler_cron")
        assert [getattr(moved, field) for field in kept] == [getattr(item, field) for field in kept]
        history = inbox.history(item.id)
        assert history[:-1] == before[item.id]
        assert (history[-1]["state"], history[-1]["reason"]) == ("pending", f"{receiver} stands in for {meant}")
    assert inbox.get(closed.id).address == FRONT

    placed = held(swarm)
    assert set(placed) == {SECOND, SECOND_SLAVE}
    assert stand_in.take_mail(swarm, SLUG) == []
    assert held(swarm) == placed
    assert inbox.pool.distribute_all() == []
    assert inbox.open_items(HOME_SLAVE) == []


@pytest.mark.feature("stand-in-seat-mail")
def test_an_item_the_lost_master_took_is_delivered_once_more_and_only_to_the_stand_in(swarm: RedisStore) -> None:
    lost, acting = (InboxStore(swarm.redis, session_id=session) for session in ("lost", "acting"))
    item = lost.send("operator", FRONT, "a taken question")
    assert lost.deliver(item.id, ONE) is not None
    opened(swarm)
    assert stand_in.take_mail(swarm, SLUG) == [item.id]
    assert acting.redeliver(item.created_at + 10**9, 1) == []
    assert lost.pending_mail(ONE) == []
    assert [row.id for row in acting.pending_mail(TWO)] == [item.id]
    delivered = acting.deliver(item.id, TWO)
    assert delivered is not None and delivered.delivery_session == "acting"
    assert stand_in.take_mail(swarm, SLUG) == []
    assert acting.pending_mail(TWO) == []


def passed(swarm: RedisStore) -> list[str]:
    """What one tick pass says of the mail of the front door pair."""
    tick: Any = import_module("scripts.swarm.tick")
    steps: dict[str, Any] = {step.name: step for step in registry.steps()}
    assert "stand in mail" in steps, "no step of the tick moves the mail"
    state = {"slug": SLUG, "config": swarm.config(SLUG), "store": swarm, "now_ms": 1, "box": {}}
    return steps["stand in mail"].call(tick, state.__getitem__)


@pytest.mark.feature("stand-in-seat-mail")
@pytest.mark.parametrize(("seat", "receiver"), [(FRONT, SECOND), (SLAVE, SECOND_SLAVE)])
def test_an_item_stored_at_the_silent_seat_after_the_first_move_reaches_the_acting_pair_on_the_next_pass(
    swarm: RedisStore, monkeypatch: pytest.MonkeyPatch, seat: str, receiver: str
) -> None:
    looked_up = slave_seats.reroute_item

    def before_the_record(redis: Any, sender: str, address: str, **rest: Any) -> str:
        to = looked_up(redis, sender, address, **rest)
        opened(swarm)
        assert stand_in.take_mail(swarm, SLUG) == []
        return to

    inbox = InboxStore(swarm.redis)
    with monkeypatch.context() as patched:
        patched.setattr(slave_seats, "reroute_item", before_the_record)
        late = inbox.send("operator", seat, "a late question")
    assert held(swarm) == {seat: [late.id]}
    before = inbox.history(late.id)

    assert passed(swarm) == ["items moved to the pair that stands in for the front door: 1"]
    assert held(swarm) == {receiver: [late.id]}
    moved = inbox.get(late.id)
    assert (moved.sender, moved.text, moved.state) == ("operator", "a late question", "pending")
    history = inbox.history(late.id)
    assert history[:-1] == before
    assert history[-1]["reason"] == f"{receiver} stands in for {seat}"

    assert passed(swarm) == []
    assert inbox.history(late.id) == history


@pytest.mark.feature("stand-in-seat-mail")
def test_a_pass_with_nothing_to_move_writes_nothing(swarm: RedisStore) -> None:
    opened(swarm)
    seen: set[str] = set()
    swarm.redis.server.on_command = lambda *command: seen.add(str(command[0]).lower())
    assert passed(swarm) == []
    assert seen and seen <= READS | FRAME


@pytest.mark.feature("stand-in-seat-mail")
def test_a_pass_over_seats_that_hold_only_closed_mail_and_a_notice_writes_nothing(swarm: RedisStore) -> None:
    inbox = InboxStore(swarm.redis)
    for seat, session in ((FRONT, ONE), (SLAVE, HOME_SLAVE)):
        inbox.close(inbox.send("operator", seat, "a settled question").id, session, "done", "answered")
    notice = inbox.send("swarm", ONE, quota_notice.HURRY)
    opened(swarm)
    assert passed(swarm) == []
    seen: set[str] = set()
    swarm.redis.server.on_command = lambda *command: seen.add(str(command[0]).lower())
    assert passed(swarm) == []
    assert seen and seen <= READS | FRAME
    assert held(swarm) == {SLAVE: [notice.id]}


@pytest.mark.feature("stand-in-seat-mail")
def test_no_pass_moves_an_item_without_a_record_or_once_the_duties_return(
    swarm: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    waiting(swarm, monkeypatch)
    placed = held(swarm)
    assert passed(swarm) == []
    opened(swarm)
    assert stand_in.mark_returning(swarm.redis, SLUG, 1)
    assert passed(swarm) == []
    assert held(swarm) == placed


@pytest.mark.feature("stand-in-seat-mail")
def test_without_a_slave_two_the_open_items_of_both_seats_move_to_master_two(
    swarm: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent = waiting(swarm, monkeypatch)
    opened(swarm)
    without_slave_two(swarm)
    stand_in.take_mail(swarm, SLUG)
    assert {seat: sorted(ids) for seat, ids in held(swarm).items()} == {
        SECOND: sorted(item.id for item in sent.values())
    }


@pytest.mark.feature("stand-in-seat-mail")
def test_items_held_by_the_hive_of_the_lost_slave_move_too(swarm: RedisStore) -> None:
    from scripts.hive import auth

    swarm.redis.hset(f"{auth.PREFIX}:member:m1", mapping={"name": "m1", "ledger": "digest"})
    swarm.redis.sadd(auth.INDEX, "m1")
    name = swarm.next_name(SLUG, "slave")
    swarm.start_execution(SLUG, AgentRecord(name, "slave", "slave", seat=SLAVE, hive="m1", state="working"))
    swarm.seats.occupy(SLAVE, name, at=2)
    inbox = InboxStore(swarm.redis, world="")
    away = inbox.home_store(SLAVE)
    assert away.world == "m1"
    item = inbox.send("operator", SLAVE, "a question on the lost hive")
    assert [row.id for row in away.open_items(SLAVE)] == [item.id]
    opened(swarm)
    assert stand_in.take_mail(swarm, SLUG) == [item.id]
    assert away.open_items(SLAVE) == []
    assert inbox.get(item.id).address == SECOND_SLAVE


@pytest.mark.feature("stand-in-seat-mail")
def test_a_notice_for_the_life_of_the_lost_master_stays_with_it(swarm: RedisStore) -> None:
    notice = InboxStore(swarm.redis).send("swarm", ONE, quota_notice.HURRY)
    assert notice.address == SLAVE
    opened(swarm)
    assert stand_in.take_mail(swarm, SLUG) == []
    assert held(swarm) == {SLAVE: [notice.id]}


@pytest.mark.feature("stand-in-seat-mail")
def test_with_no_stand_in_no_item_moves(swarm: RedisStore, monkeypatch: pytest.MonkeyPatch) -> None:
    waiting(swarm, monkeypatch)
    placed = held(swarm)
    assert stand_in.take_mail(swarm, SLUG) == []
    opened(swarm)
    assert stand_in.close_record(swarm.redis, SLUG, 1, 2)
    assert stand_in.take_mail(swarm, SLUG) == []
    assert held(swarm) == placed


@pytest.mark.feature("stand-in-seat-mail")
def test_no_cron_row_changes_while_a_stand_in_acts(
    swarm: RedisStore, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def nothing(cron: seat_crons.SeatCron, where: seat_crons.Place) -> list[str]:
        return []

    on = seat_crons.document(swarm, SLUG)
    monkeypatch.setattr(seat_crons, "lacking", nothing)
    monkeypatch.setattr(seat_crons, "scheduler", lambda slug: on)
    monkeypatch.setattr(seat_crons, "swarms", lambda: swarm)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    for owner, seat, expression in (
        ("master@323133-0991", FRONT, seat_crons.CRONS[0].expression),
        ("slave@323133-0992", SLAVE, "8,38 * * * *"),
        ("slave@323133-0993", SECOND_SLAVE, "10,40 * * * *"),
        (seat_crons.OWNER, SECOND_SLAVE, seat_crons.SLAVE_REPORT),
    ):
        commands.add_cron(on, owner, InboxSlot(seat), "by hand", expression=expression, now=T0)

    def rows() -> dict[str, dict[str, Any]]:
        return {row["id"]: row for row in on.records()}

    before = rows()
    opened(swarm)
    assert seat_crons.ensure(on, swarm.config(SLUG), tmp_path) == []
    ON_JOIN(SLUG, ONE)
    for slave in (SLAVE, SECOND_SLAVE):
        seat_crons.on_slave_placed(SLUG, slave)
        seat_crons.on_slave_retired(SLUG, slave)
    assert rows() == before

    assert stand_in.close_record(swarm.redis, SLUG, 1, 2)
    seat_crons.ensure(on, swarm.config(SLUG), tmp_path)
    seat_crons.on_slave_retired(SLUG, SECOND_SLAVE)
    assert rows() != before


@pytest.mark.feature("stand-in-seat-mail")
def test_the_live_check_plays_the_move_and_fails_once_mail_stays_behind(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.events import state
    from scripts.feature_checks import stand_in_mail
    from scripts.swarm import fresh_proof

    def nothing(store: RedisStore, slug: str) -> list[str]:
        return []

    def shared(*_: object, **__: object) -> str:
        return "bus"

    def refused(bucket: str) -> None:
        raise AssertionError(f"the check opened the live store {bucket}")

    def outside(*_: object, **__: object) -> None:
        raise AssertionError("the check opened an outside connection")

    monkeypatch.setattr(state, "backend", shared)
    monkeypatch.setattr(state, "open_state", refused)
    monkeypatch.setattr(socket.socket, "connect", outside)
    monkeypatch.setattr(asyncio.BaseEventLoop, "create_connection", outside)
    assert fresh_proof.CHECKS["stand-in-seat-mail"] is stand_in_mail.moved
    assert stand_in_mail.main() == 0
    monkeypatch.setattr(stand_in, "take_mail", nothing)
    assert stand_in_mail.main() == 1
    assert "FAIL" in capsys.readouterr().out
