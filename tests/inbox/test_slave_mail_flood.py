"""A slave seat that changes hands passes on only the mail that still needs an answer, and a seat keeps one open item
of each cron: on 24 December a new slave took over 652 items and never reached its progress email check."""

from collections import Counter
from collections.abc import Callable
from typing import Any

import pytest

from scripts.events.redis_state import RedisStateStore
from scripts.hive import auth, scope
from scripts.inbox import exits
from scripts.inbox.store import InboxStore, Item, now_ms
from scripts.scheduler.slots import InboxSlot
from scripts.swarm import seat_crons
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from scripts.swarm_v2 import slave_seats

pytestmark = pytest.mark.unit

SEAT, FRONT = "slave@sw", "master@sw"
MASTER, DISPATCHER = "master@a1b2c3-0009", "dispatcher@a1b2c3-0004"
EMAIL = "Progress email due check (seat cron): run due_check.sh"
CRONS = {
    EMAIL: (seat_crons.OWNER, 9),
    "Resource check (seat cron): find CPU and memory leaks": (seat_crons.OWNER, 9),
    "Task completion check (seat cron), your main duty": (seat_crons.OWNER, 8),
    "LEDGER WORK CHECK, the operator's mandatory ten minute check": (MASTER, 26),
}
NOTICES: tuple[tuple[str, int, Callable[[int], str]], ...] = (
    ("swarm", 90, lambda n: f"Health findings on swarm sw: step starvation rose from {n} to {n + 1}."),
    ("swarm", 90, lambda n: f"A follow-up cut-{n} on ledger sw is still open fifteen minutes after it was added"),
    ("swarm", 90, lambda n: f"Dev push round https://github.com/o/r/actions/runs/{n} is red"),
    ("ledger", 22, lambda n: f"On ledger sw: alert al-{n} (sync): the page is behind"),
    (DISPATCHER, 18, lambda n: f"Dispatcher report {n}: every trigger but five is settled"),
    ("tick@sw", 11, lambda n: f"Master loop duties for swarm sw, computed by the tick from pass {n}"),
)
ASKED = (
    ("engineer@a1b2c3-0021", "May I raise the timeout of the merge step?"),
    ("ci@a1b2c3-0033", "Which runner takes the lab job?"),
    (MASTER, "Close task t7 once its image runs."),
)


@pytest.fixture
def redis(monkeypatch: pytest.MonkeyPatch) -> Any:
    from tests.store_double import StoreDouble

    monkeypatch.setattr(scope, "member", lambda: "")
    double: Any = StoreDouble()
    RedisStore(double).create(SwarmConfig("sw", "/repo", 1, 0))
    double.hset(f"{auth.PREFIX}:member:m1", mapping={"name": "m1", "ledger": "digest"})
    double.sadd(auth.INDEX, "m1")
    return double


def seated(redis: Any, hive: str = "", previous: str = "") -> AgentRecord:
    """The next slave of the seat, started on the hive and seated now."""
    store = RedisStore(redis)
    name: str = store.next_name("sw", "slave")
    record = AgentRecord(name, "slave", "slave", seat=SEAT, state="working", hive=hive)
    admitted = store.start_execution("sw", record, previous)
    store.seats.occupy(SEAT, name, now_ms())
    return admitted


def leaves(redis: Any, slave: AgentRecord) -> None:
    RedisStore(redis).drop_agent("sw", slave.name)
    exits.settle(InboxStore(redis), slave.name, "", "stopped")


def followed(redis: Any, slave: AgentRecord, hive: str = "") -> AgentRecord:
    """The slave leaves and the next one takes its seat, before the tick sweeps the exits."""
    leaves(redis, slave)
    return seated(redis, hive, slave.execution_id)


def flood(redis: Any) -> tuple[list[str], list[str]]:
    """Fill the seat as the one of 24 December was; the ids asked by agents and the newest id of each cron."""
    inbox, crons = InboxStore(redis), InboxStore(redis, scheduler_cron=True)
    asked = [inbox.send(sender, SEAT, text).id for sender, text in ASKED]
    for sender, count, text in NOTICES:
        for n in range(count):
            inbox.send(sender, SEAT, text(n))
    newest = [[crons.send(owner, SEAT, text).id for _ in range(count)][-1] for text, (owner, count) in CRONS.items()]
    return asked, newest


def taken(redis: Any, slave: AgentRecord, world: str = "") -> None:
    inbox = InboxStore(redis, world=world)
    for item in inbox.open_items(SEAT):
        inbox.deliver(item.id, slave.name)
        inbox.confirm(item.id, slave.name)


def mail(redis: Any, slave: AgentRecord, world: str = "") -> list[Item]:
    return InboxStore(redis, world=world).open_mail(slave.name)


@pytest.mark.feature("slave-mail-flood")
@pytest.mark.parametrize("state", ["pending", "confirmed"])
@pytest.mark.parametrize(("before", "after"), [("", ""), ("m1", "m1"), ("", "m1"), ("m1", "")])
def test_the_next_slave_gets_what_agents_asked_and_one_item_a_cron(
    redis: Any, before: str, after: str, state: str
) -> None:
    slave = seated(redis, before)
    asked, newest = flood(redis)
    assert len(InboxStore(redis, world=before).open_items(SEAT)) == 376
    if state == "confirmed":
        taken(redis, slave, before)
    following = followed(redis, slave, after)
    exits.sweep(InboxStore(redis), "sw", RedisStore(redis), dict)
    assert sorted(item.id for item in mail(redis, following, after)) == sorted(asked + newest)
    assert {item.state for item in mail(redis, following, after)} == {"pending"}
    assert [InboxStore(redis).open_items(address) for address in ("ledger", "tick@sw", MASTER, FRONT)] == [[]] * 4


@pytest.mark.feature("slave-mail-flood")
@pytest.mark.parametrize("state", ["pending", "confirmed"])
def test_a_slave_seated_before_the_old_one_is_settled_gets_no_flood_either(redis: Any, state: str) -> None:
    slave = seated(redis)
    asked, newest = flood(redis)
    if state == "confirmed":
        taken(redis, slave)
    store = RedisStore(redis)
    name: str = store.next_name("sw", "slave")
    store.put_agent("sw", AgentRecord(name, "slave", "slave", seat=SEAT, state="working"))
    store.seats.occupy(SEAT, name, now_ms() + 1)
    late = InboxStore(redis).send("swarm", SEAT, "Health findings on swarm sw: stale claim rose from 1 to 2.")
    redis.hset(InboxStore(redis).key("item", late.id), "created_at", str(late.created_at + 2))
    leaves(redis, slave)
    exits.sweep(InboxStore(redis), "sw", store, dict)
    left = sorted(item.id for item in InboxStore(redis).open_mail(name))
    assert left == sorted([*asked, *newest, late.id])


@pytest.mark.feature("slave-mail-flood")
def test_a_notice_that_ends_says_why_and_only_a_dispatcher_still_at_work_is_told(redis: Any) -> None:
    store, inbox = RedisStore(redis), InboxStore(redis)
    slave = seated(redis)
    left: str = store.next_name("sw", "dispatch")
    store.seats.occupy("dispatcher@sw", left, now_ms())
    working: str = store.next_name("sw", "dispatch")
    store.start_execution("sw", AgentRecord(working, "dispatch", "dispatch", seat="dispatcher@sw", state="working"), "")
    store.seats.occupy("dispatcher@sw", working, now_ms())
    count = inbox.send("swarm", SEAT, "Health findings on swarm sw: stale claim rose from 1 to 2.")
    report = inbox.send(working, SEAT, "Please close task t9, I cannot.")
    gone = inbox.send(left, SEAT, "An older dispatcher's report")
    leaves(redis, slave)
    ended = f"done: {slave.name} stopped; the next notice of its kind comes by itself"
    assert [(inbox.get(item.id).state, inbox.get(item.id).reason) for item in (count, report, gone)] == [
        ("done", ended)
    ] * 3
    [told] = inbox.open_items(working)
    assert (told.sender, told.fyi) == ("swarm", True)
    assert told.text.startswith(f"{slave.name} stopped before closing your message {report.id}: Please close task t9")
    assert inbox.open_items(left) == inbox.open_items(FRONT) == inbox.open_items(SEAT) == []


@pytest.mark.feature("slave-mail-flood")
def test_the_handoff_of_a_retired_master_reaches_the_next_slave(redis: Any) -> None:
    from scripts.swarm_v2 import master_scale

    store, inbox = RedisStore(redis), InboxStore(redis)
    slave = seated(redis)
    store.put_handoff("sw", "master-2", "# Handoff v2\nnotes", seat="master-2@sw")
    master_scale._retire("sw", store, "master-2@sw", None, now_ms())
    [handed] = inbox.open_items(SEAT)
    assert handed.text.endswith("# Handoff v2\nnotes")
    assert [item.id for item in mail(redis, followed(redis, slave))] == [handed.id]


@pytest.mark.feature("slave-mail-flood")
def test_a_slave_retired_with_its_master_leaves_no_flood_at_the_master_seat(redis: Any) -> None:
    seated(redis)
    asked, newest = flood(redis)
    slave_seats._redirect_to_master(RedisStore(redis), "sw", SEAT, "master")
    inbox = InboxStore(redis)
    assert sorted(item.id for item in inbox.open_items(FRONT)) == sorted(asked + newest)
    assert inbox.open_items(SEAT) == []


def fires(redis: Any, run: str, text: str = EMAIL, address: str = SEAT, kind: str = "cron", by: str = "") -> str:
    """One delivery of a schedule to the seat, as the scheduler makes it; its item id."""
    event = {"kind": kind, "owner": by or seat_crons.OWNER, "payload": text}
    delivery = f"{run}:{text[:8]}"
    InboxSlot(address).deliver(event, delivery, RedisStateStore(redis, "scheduler"))
    return delivery


@pytest.mark.feature("slave-mail-flood")
@pytest.mark.parametrize("state", ["pending", "delivered", "confirmed", "read"])
def test_a_second_item_of_a_cron_replaces_its_open_first_one(redis: Any, state: str) -> None:
    inbox, slave = InboxStore(redis), seated(redis)
    asked = inbox.send("engineer@a1b2c3-0021", SEAT, EMAIL).id
    timer, other = fires(redis, "t1", kind="timer"), fires(redis, "r1", "Resource check (seat cron)")
    first = fires(redis, "r1")
    if state in ("delivered", "confirmed"):
        inbox.deliver(first, slave.name)
    if state == "confirmed":
        inbox.confirm(first, slave.name)
    if state == "read":
        inbox.read(first, slave.name)
    second = fires(redis, "r2")
    assert sorted(item.id for item in inbox.open_items(SEAT)) == sorted([asked, timer, other, second])
    closed = inbox.get(first)
    assert (closed.state, closed.reason) == ("done", f"done: replaced by {second}, the newer item of the same cron")
    fires(redis, "r2")
    assert inbox.get(second).state == "pending"


@pytest.mark.feature("slave-mail-flood")
def test_a_new_cron_item_replaces_one_still_waiting_in_the_world_of_the_last_slave(redis: Any) -> None:
    slave = seated(redis)
    first = fires(redis, "r1")
    followed(redis, slave, "m1")
    second = fires(redis, "r2")
    assert InboxStore(redis).open_items(SEAT) == []
    assert InboxStore(redis).get(first).state == "done"
    assert [item.id for item in InboxStore(redis, world="m1").open_items(SEAT)] == [second]


@pytest.mark.feature("slave-mail-flood")
def test_every_master_seat_the_pool_hands_a_cron_to_keeps_one_item(redis: Any) -> None:
    store, inbox = RedisStore(redis), InboxStore(redis)
    seats = [FRONT, "master-2@sw"]
    for number, seat in enumerate(seats, 1):
        store.put_agent("sw", AgentRecord(f"sw-master-{number}", "master", "master", seat=seat, state="working"))
        store.seats.occupy(seat, f"sw-master-{number}", at=1)
    sent = [fires(redis, f"r{n}", address=FRONT, by=MASTER) for n in range(6)]
    held = Counter(item.address for item in map(inbox.get, sent) if item.state == "pending")
    assert held == Counter(seats)


@pytest.mark.feature("slave-mail-flood")
def test_the_email_check_after_a_hand_over_is_the_one_the_new_slave_gets(redis: Any) -> None:
    slave = seated(redis)
    fires(redis, "at-23-13")
    missed = fires(redis, "at-23-43")
    taken(redis, slave)
    following = followed(redis, slave)
    assert [item.id for item in mail(redis, following)] == [missed]
    due = fires(redis, "at-00-13")
    exits.sweep(InboxStore(redis), "sw", RedisStore(redis), dict)
    assert [(item.id, item.text) for item in mail(redis, following)] == [(due, EMAIL)]


@pytest.mark.feature("slave-mail-flood")
def test_the_registered_check_fails_once_a_notice_or_an_old_cron_item_is_passed_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.inbox import notices
    from scripts.swarm import fresh_proof

    assert fresh_proof._observe("slave-mail-flood") is True
    with monkeypatch.context() as patched:
        patched.setattr(notices, "repeats", lambda item: False)
        assert fresh_proof._observe("slave-mail-flood") is False
    with monkeypatch.context() as patched:
        patched.setattr(notices, "replaced", lambda items: [])
        assert fresh_proof._observe("slave-mail-flood") is False
    monkeypatch.setattr(exits, "_next_slave_seat", lambda inbox, name: "")
    assert fresh_proof._observe("slave-mail-flood") is False
