"""A host runner moves its seat crons into the swarm's seat cron document before it claims them, so the host document,
the host's backup pass and the tick deliver each due slot once; a cron aimed elsewhere stays and fires on the host, and
a dead pod's document is never read."""

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.events.redis_state import RedisStateStore
from scripts.inbox.store import InboxStore, now_ms
from scripts.scheduler import commands
from scripts.scheduler.core import Scheduler
from scripts.scheduler.slots import CallableSlot, InboxSlot
from scripts.swarm import seat_crons
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig

pytestmark = pytest.mark.unit

SLUG = "sw"
SEAT = "master@sw"
OWNER = "master@323133-1602"
EVERY_TEN = "*/10 * * * *"
T0 = 1_800_000_000.0
CALLED: list[str] = []


def sweep(event: dict[str, Any], delivery_id: str, state: Any) -> None:
    CALLED.append(delivery_id)


def _world() -> tuple[Any, RedisStore, Scheduler]:
    from tests.store_double import StoreDouble

    redis = StoreDouble()
    store = RedisStore(redis)
    store.create(SwarmConfig(SLUG, "/repo", 2, 1))
    return redis, store, Scheduler(RedisStateStore(redis, "scheduler"), machine="workstation")


def _texts(redis: Any) -> list[str]:
    return [item.text for item in InboxStore(redis).inbox(SEAT)]


def _claim_undelivered(on: Scheduler, now: float, monkeypatch: pytest.MonkeyPatch, reached: str = "") -> None:
    """Claim the due rows of the document while every inbox but the reached one is down, as a runner that dies before
    its delivery ends does."""
    deliver = InboxSlot.deliver

    def down(slot: InboxSlot, event: dict[str, Any], delivery_id: str, state: Any) -> None:
        if slot.address != reached:
            raise OSError("inbox down")
        deliver(slot, event, delivery_id, state)

    with monkeypatch.context() as patched:
        patched.setattr(InboxSlot, "deliver", down)
        on.run_due(now=now)


def _receipt(record: dict[str, Any]) -> str:
    return f"{record['pending']['id']}:{record['pending']['slots'][0]['id']}"


@pytest.mark.feature("seat-crons-swarm-document")
def test_a_pending_seat_cron_keeps_its_owner_and_payload_while_it_is_read(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    redis, store, host = _world()
    swarm = seat_crons.document(store, SLUG)
    rows = [(OWNER, "doc check"), ("master@323133-1603", "sheet check")]
    made = [
        commands.add_cron(swarm, owner, InboxSlot(SEAT), text, expression=EVERY_TEN, now=T0) for owner, text in rows
    ]
    due = made[0]["due"]
    _claim_undelivered(swarm, due, monkeypatch)
    held = {view["id"]: swarm.get(view["id"]).record for view in made}
    assert [record["state"] for record in held.values()] == ["pending", "pending"]

    seat_crons.serve(host, now=due)
    listed = {view["id"]: view for on in seat_crons.documents(store) for view in commands.entries(on, "cron")}
    seat_crons.ensure(swarm, store.config(SLUG), tmp_path)

    assert [(listed[view["id"]]["owner"], listed[view["id"]]["payload"]) for view in made] == rows
    assert {entry_id: swarm.get(entry_id).record for entry_id in held} == held

    seat_crons.fire(store, SLUG, due + 1)

    items = {item.id: (item.sender, item.text) for item in InboxStore(redis).inbox(SEAT)}
    assert [items.get(_receipt(record)) for record in held.values()] == rows


@pytest.mark.feature("seat-crons-swarm-document")
@pytest.mark.parametrize("left_in", ["host document", "swarm document"])
def test_a_host_that_adopts_the_seat_crons_takes_a_row_already_pending(
    monkeypatch: pytest.MonkeyPatch, left_in: str
) -> None:
    redis, store, host = _world()
    swarm = seat_crons.document(store, SLUG)
    holder = host if left_in == "host document" else swarm
    made = commands.add_cron(holder, OWNER, InboxSlot(SEAT), "doc check", expression=EVERY_TEN, now=T0)
    _claim_undelivered(holder, made["due"], monkeypatch)
    receipt = _receipt(holder.get(made["id"]).record)

    seat_crons.serve(host, now=made["due"])
    seat_crons.fire(store, SLUG, made["due"] + 1)

    assert [(item.id, item.sender, item.text) for item in InboxStore(redis).inbox(SEAT)] == [
        (receipt, OWNER, "doc check")
    ]
    assert made["id"] not in host.document()["entries"]
    assert [(view["id"], view["state"], view["due"]) for view in commands.entries(swarm, "cron")] == [
        (made["id"], "active", made["due"] + 600)
    ]


@pytest.mark.feature("seat-crons-swarm-document")
def test_a_seat_cron_that_moves_seat_while_pending_leaves_no_row_behind_and_doubles_none(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    redis, store, _ = _world()
    swarm = seat_crons.document(store, SLUG)
    made = commands.add_cron(swarm, OWNER, InboxSlot(SEAT), "by hand", expression="19,49 * * * *", now=T0)
    _claim_undelivered(swarm, made["due"], monkeypatch)
    assert swarm.get(made["id"]).state == "pending"

    seat_crons.ensure(swarm, store.config(SLUG), tmp_path)

    rows = [
        (view["targets"][0]["address"], view["expression"], view["state"]) for view in commands.entries(swarm, "cron")
    ]
    assert sorted(rows) == [(SEAT, "17 * * * *", "active"), ("slave@sw", "19,49 * * * *", "active")]

    seat_crons.fire(store, SLUG, made["due"] + 1)

    texts = [item.text for seat in (SEAT, "slave@sw") for item in InboxStore(redis).inbox(seat)]
    assert "by hand" not in texts
    assert len([text for text in texts if text.startswith("Task completion check")]) == 1


@pytest.mark.feature("seat-crons-swarm-document")
@pytest.mark.parametrize("copy", ["waiting", "pending", "fired"])
def test_a_pending_seat_cron_moved_onto_its_copy_is_delivered_once(monkeypatch: pytest.MonkeyPatch, copy: str) -> None:
    redis, store, host = _world()
    swarm = seat_crons.document(store, SLUG)
    kept = commands.add_cron(swarm, OWNER, InboxSlot(SEAT), "doc check", expression=EVERY_TEN, now=T0)
    commands.add_cron(host, OWNER, InboxSlot(SEAT), "doc check", expression=EVERY_TEN, now=T0)
    due = kept["due"]
    _claim_undelivered(host, due, monkeypatch)
    if copy == "pending":
        _claim_undelivered(swarm, due, monkeypatch)
    elif copy == "fired":
        seat_crons.fire(store, SLUG, due)

    seat_crons.serve(host, now=due)
    host.run_due(now=due)
    seat_crons.fire(store, SLUG, due + 1)

    assert _texts(redis) == ["doc check"]
    assert commands.entries(host, "cron") == []
    assert [view["id"] for view in commands.entries(swarm, "cron")] == [kept["id"]]

    seat_crons.fire(store, SLUG, due + 600)

    assert _texts(redis) == ["doc check", "doc check"]


@pytest.mark.feature("seat-crons-swarm-document")
def test_a_partly_delivered_seat_cron_moved_onto_its_pending_copy_doubles_no_target(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    redis, store, host = _world()
    swarm = seat_crons.document(store, SLUG)
    second = "master-2@sw"
    for on in (swarm, host):
        made = commands.add_cron(on, OWNER, InboxSlot(SEAT), "doc check", expression=EVERY_TEN, now=T0)
        on.get(made["id"]).timeout.connect(InboxSlot(second))
        _claim_undelivered(on, made["due"], monkeypatch, reached=SEAT if on is host else "")
    claimed = host.records()[0]["pending"]
    due = claimed["scheduled_at"]
    assert len(claimed["delivered"]) == 1

    seat_crons.serve(host, now=due)
    host.run_due(now=due)
    seat_crons.fire(store, SLUG, due + 1)

    items = [item.id for seat in (SEAT, second) for item in InboxStore(redis).inbox(seat)]
    assert sorted(items) == sorted(f"{claimed['id']}:{slot['id']}" for slot in claimed["slots"])
    assert [view["state"] for view in commands.entries(swarm, "cron")] == ["active"]


@pytest.mark.feature("seat-crons-swarm-document")
def test_a_swarm_store_that_refuses_a_pending_seat_cron_leaves_it_pending_on_the_host(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from redis.exceptions import NoPermissionError

    redis, _, host = _world()
    made = commands.add_cron(host, OWNER, InboxSlot(SEAT), "doc check", expression=EVERY_TEN, now=T0)
    _claim_undelivered(host, made["due"], monkeypatch)
    left = host.get(made["id"]).record

    def refuse(change: Any) -> None:
        raise NoPermissionError("read only")

    monkeypatch.setattr(seat_crons, "document", lambda store, slug: SimpleNamespace(change=refuse))
    with pytest.raises(NoPermissionError):
        seat_crons.serve(host, now=made["due"])

    assert host.get(made["id"]).record == left
    host.run_due(now=made["due"] + 1)
    assert [item.id for item in InboxStore(redis).inbox(SEAT)] == [_receipt(left)]


@pytest.mark.feature("seat-crons-swarm-document")
def test_a_relayed_seat_cron_is_delivered_once_per_slot_and_callables_and_dead_pods_stay_put() -> None:
    redis, store, host = _world()
    dead = Scheduler(RedisStateStore(redis, "scheduler"), machine="hive-pod-gone")
    CALLED.clear()
    check = commands.add_cron(host, OWNER, InboxSlot(SEAT), "doc check", expression=EVERY_TEN, now=T0)
    swept = commands.add_cron(
        host, "operator", CallableSlot.from_callback(sweep), "sweep", expression=EVERY_TEN, now=T0
    )
    stale = commands.add_cron(dead, seat_crons.SAFETY_OWNER, InboxSlot(SEAT), "stale", expression="17 * * * *", now=T0)
    due = check["due"]

    seat_crons.serve(host, now=due)
    host.run_due(now=due)
    seat_crons.fire(store, SLUG, due)
    seat_crons.serve(host, now=due)
    host.run_due(now=due)

    swarm = seat_crons.document(store, SLUG)
    moved = swarm.get(check["id"]).record
    assert (moved["owner"], moved["payload"], moved["expression"]) == (OWNER, "doc check", EVERY_TEN)
    assert check["id"] not in host.document()["entries"]
    assert host.document()["seat_docs"] == {SLUG: True}
    assert [view["id"] for view in commands.entries(host, "cron")] == [swept["id"]]
    assert _texts(redis) == ["doc check"]
    assert len(CALLED) == 1

    seat_crons.fire(store, SLUG, due + 600)
    seat_crons.serve(host, now=due + 600)
    host.run_due(now=due + 600)
    seat_crons.fire(store, SLUG, due + 601)

    assert _texts(redis) == ["doc check", "doc check"]
    assert len(CALLED) == 2
    assert dead.get(stale["id"]).record["state"] == "active"
    assert dead.get(stale["id"]).record["due"] == stale["due"]


@pytest.mark.feature("seat-crons-swarm-document")
def test_a_relayed_copy_of_a_cron_the_swarm_document_holds_is_folded_into_it() -> None:
    redis, store, host = _world()
    kept = commands.add_cron(
        seat_crons.document(store, SLUG), OWNER, InboxSlot(SEAT), "doc check", expression=EVERY_TEN, now=T0
    )
    commands.add_cron(host, OWNER, InboxSlot(SEAT), "doc check", expression=EVERY_TEN, now=T0)

    seat_crons.serve(host, now=kept["due"])

    assert [view["id"] for view in commands.entries(seat_crons.document(store, SLUG), "cron")] == [kept["id"]]
    assert commands.entries(host, "cron") == []
    assert _texts(redis) == ["doc check"]


@pytest.mark.feature("seat-crons-swarm-document")
def test_ensure_writes_the_swarm_document(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _, store, host = _world()
    monkeypatch.setattr(commands, "connect", lambda: host)

    seat_crons.ensure(seat_crons.scheduler(SLUG), store.config(SLUG), tmp_path)

    found = sorted(view["expression"] for view in commands.entries(seat_crons.document(store, SLUG), "cron"))
    assert found == ["17 * * * *", "19,49 * * * *"]
    assert commands.entries(host, "cron") == []
    assert host.document()["seat_docs"] == {SLUG: True}


def _slave(store: RedisStore, name: str, at: int) -> None:
    store.put_agent(SLUG, AgentRecord(name, "slave", "slave", seat="slave@sw", state="working"))
    store.seats.occupy("slave@sw", name, at)


@pytest.mark.feature("slave-mail-flood")
@pytest.mark.parametrize("taken", [False, True])
@pytest.mark.parametrize("seat", [SEAT, "slave@sw"])
def test_a_seat_keeps_one_open_item_per_cron(seat: str, taken: bool) -> None:
    redis, store, _ = _world()
    _slave(store, "sw-slave-1", 1)
    swarm, inbox = seat_crons.document(store, SLUG), InboxStore(redis)
    owner = seat_crons.SAFETY_OWNER if seat == SEAT else seat_crons.OWNER
    made = [
        commands.add_cron(swarm, owner, InboxSlot(seat), text, expression=EVERY_TEN, now=T0)
        for text in ("email check", "resource check")
    ]
    due = made[0]["due"]
    by_hand = inbox.send("master@323133-1692", seat, "email check")
    seat_crons.fire(store, SLUG, due)
    first = [item for item in inbox.open_items(seat) if item.id != by_hand.id]
    if taken:
        for item in first:
            inbox.deliver(item.id, "sw-slave-1")

    seat_crons.fire(store, SLUG, due + 600)
    seat_crons.fire(store, SLUG, due + 1200)

    left = [item for item in inbox.open_items(seat) if item.id != by_hand.id]
    assert sorted(item.text for item in left) == ["email check", "resource check"]
    assert not {item.id for item in left} & {item.id for item in first}
    assert inbox.get(by_hand.id).state == "pending"
    assert {inbox.get(item.id).state for item in first} == {"done"}


@pytest.mark.feature("slave-mail-flood")
def test_the_next_slave_gets_the_email_check_that_follows_a_hand_over() -> None:
    from scripts.inbox import exits

    redis, store, _ = _world()
    _slave(store, "sw-slave-1", 1)
    swarm, inbox = seat_crons.document(store, SLUG), InboxStore(redis)
    text = "Progress email due check (seat cron)"
    due = commands.add_cron(swarm, seat_crons.OWNER, InboxSlot("slave@sw"), text, expression=EVERY_TEN, now=T0)["due"]
    for turn in range(5):
        seat_crons.fire(store, SLUG, due + 600 * turn)
    asked = inbox.send("engineer@323133-28063", "slave@sw", "please close my task")

    store.drop_agent(SLUG, "sw-slave-1")
    exits.settle(inbox, "sw-slave-1", "", "handed off")
    _slave(store, "sw-slave-2", now_ms())
    exits.sweep(inbox, SLUG, store, dict)
    assert [item.id for item in inbox.pending_mail("sw-slave-2")] == [asked.id]

    seat_crons.fire(store, SLUG, due + 3000)
    exits.sweep(inbox, SLUG, store, dict)
    assert sorted(item.text for item in inbox.pending_mail("sw-slave-2")) == [text, "please close my task"]
