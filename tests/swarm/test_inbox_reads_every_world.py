"""Swarm modules judge a message by the inbox of the hive that holds it, not by the controller's inbox alone."""

from dataclasses import replace
from typing import Any
from unittest.mock import patch

import pytest

from scripts.hive import auth, handoff_order, registry
from scripts.inbox.store import CLOSED, InboxStore, Item
from scripts.swarm import affinity, dispatch_seat, doc_report, master_move, master_wake
from scripts.swarm.store import MASTER, AgentRecord, RedisStore, SwarmConfig
from tests.swarm.test_master_hive_failover import NOW, hive
from tests.swarm.test_tick import FakeRuntime

SLUG = "sw"
FRONT = f"master@{SLUG}"
WINDOW = master_wake.WINDOW_MS
WORLDS = pytest.mark.parametrize("world", ["", "m2"])


@pytest.fixture
def swarm() -> RedisStore:
    """A running swarm whose hives m1 and m2 joined as members."""
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    store.create(SwarmConfig(SLUG, "/repo", max_eng=0, max_ci=0))
    store.update(SLUG, state="running", autonomy="full")
    for member in ("m1", "m2"):
        store.redis.hset(f"{auth.PREFIX}:member:{member}", mapping={"name": member, "ledger": "digest"})
        store.redis.sadd(auth.INDEX, member)
    return store


def _seated(swarm: RedisStore, world: str, lane: str = MASTER, seat: str = MASTER) -> tuple[AgentRecord, InboxStore]:
    """The agent of seat, run by hive world or by the controller for '', and the inbox its mail lands in."""
    name, address = swarm.next_name(SLUG, lane), f"{seat}@{SLUG}"
    record = AgentRecord(name, lane, seat, seat=address, hive=world, harness="claude", pane_id="w1:m1")
    agent = swarm.start_execution(SLUG, replace(record, state="working", account="one"))
    swarm.seats.occupy(address, name, 1)
    return agent, InboxStore(swarm.redis, world=world)


def _closed(receiving: InboxStore, item_id: str) -> str:
    item = receiving.get(item_id)
    assert item.state in CLOSED
    return item.reason


@pytest.mark.feature("swarm-inbox-reads-every-world")
@WORLDS
def test_an_affinity_order_ends_when_its_master_hands_off(swarm: RedisStore, world: str) -> None:
    _, receiving = _seated(swarm, world)
    swarm.update(SLUG, lanes={MASTER: {"agent": "codex"}})
    found = affinity.order(swarm, SLUG, NOW)
    assert found

    affinity.handed_off(swarm, SLUG)

    assert _closed(receiving, found["item"]) == "done: the master handed off its seat"


@pytest.mark.feature("swarm-inbox-reads-every-world")
@WORLDS
def test_an_affinity_set_back_withdraws_its_order(swarm: RedisStore, world: str) -> None:
    _, receiving = _seated(swarm, world)
    swarm.update(SLUG, lanes={MASTER: {"agent": "codex"}})
    found = affinity.order(swarm, SLUG, NOW)
    assert found
    swarm.update(SLUG, lanes={MASTER: {"agent": "claude"}})

    assert affinity.order(swarm, SLUG, NOW + 1) is None

    assert affinity.pending(swarm, SLUG) is None
    assert _closed(receiving, found["item"]).endswith("the master affinity was set back")


def _wake(swarm: RedisStore, master: AgentRecord, doc: dict[str, Any], at: int) -> list[str]:
    runtime: Any = FakeRuntime()
    runtime.live.add(master.name)
    runtime.statuses[master.name] = "idle"
    return master_wake.run(SLUG, swarm, runtime, doc, at)


def _woke(master: AgentRecord) -> list[str]:
    return [f"sent idle master {master.name} the backstop through its inbox to work waiting Priorities"]


@pytest.mark.feature("swarm-inbox-reads-every-world")
@WORLDS
def test_an_idle_master_with_only_mail_waiting_is_woken(swarm: RedisStore, world: str) -> None:
    master, receiving = _seated(swarm, world)
    waiting = InboxStore(swarm.redis).send("worker", master.name, "Work waits")
    assert receiving.get(waiting.id).state == "pending"

    assert _wake(swarm, master, {}, NOW) == []
    assert _wake(swarm, master, {}, NOW + WINDOW) == _woke(master)


@pytest.mark.feature("swarm-inbox-reads-every-world")
@WORLDS
def test_an_unread_backstop_is_not_sent_again_and_a_read_one_is_replaced(swarm: RedisStore, world: str) -> None:
    master, receiving = _seated(swarm, world)
    doc = {"followups": [{"id": "f", "done": False}]}
    _wake(swarm, master, doc, NOW)
    assert _wake(swarm, master, doc, NOW + WINDOW) == _woke(master)
    [first] = receiving.open_items(FRONT)

    assert _wake(swarm, master, doc, NOW + 2 * WINDOW) == []
    assert [item.id for item in receiving.open_items(FRONT)] == [first.id]

    receiving.read(first.id, FRONT)
    assert _wake(swarm, master, doc, NOW + 2 * WINDOW + 1) == _woke(master)
    assert _closed(receiving, first.id) == "done: a newer backstop replaced it"
    assert len(receiving.open_items(FRONT)) == 1


def _move(swarm: RedisStore, to: str) -> dict[str, Any]:
    hive(swarm, to)
    return master_move.order(swarm, SLUG, to, NOW)


@pytest.mark.feature("swarm-inbox-reads-every-world")
@WORLDS
def test_a_move_order_ends_once_the_master_moved(swarm: RedisStore, world: str) -> None:
    _, receiving = _seated(swarm, world)
    found = _move(swarm, "spare")

    master_move.placed(swarm, SLUG)

    assert master_move.pending(swarm, SLUG) is None
    assert _closed(receiving, found["item"]) == "done: the master moved to its hive"


@pytest.mark.feature("swarm-inbox-reads-every-world")
@WORLDS
def test_a_second_move_order_replaces_the_first(swarm: RedisStore, world: str) -> None:
    _, receiving = _seated(swarm, world)
    first, second = _move(swarm, "spare"), _move(swarm, "other")

    assert _closed(receiving, first["item"]).endswith("the master move was replaced")
    assert receiving.get(second["item"]).state == "pending"


@pytest.mark.feature("swarm-inbox-reads-every-world")
@WORLDS
def test_an_order_its_reader_already_closed_is_withdrawn_without_a_refusal(swarm: RedisStore, world: str) -> None:
    _, receiving = _seated(swarm, world)
    swarm.update(SLUG, lanes={MASTER: {"agent": "codex"}})
    orders: list[Any] = [affinity.order(swarm, SLUG, NOW), _move(swarm, "spare")]
    for found in orders:
        receiving.close(found["item"], FRONT, "done", "handled")
    swarm.update(SLUG, lanes={MASTER: {"agent": "claude"}})

    assert affinity.order(swarm, SLUG, NOW + 1) is None
    assert _move(swarm, "other")["to"] == "other"

    assert affinity.pending(swarm, SLUG) is None
    assert [_closed(receiving, found["item"]) for found in orders] == ["done: handled"] * 2


def _drain(swarm: RedisStore, value: str) -> list[str]:
    registry.update(swarm.redis, "m2", [f"draining={value}"], drain=registry.Drain("master", "maintenance"))
    return master_move.drain_orders(SLUG, swarm.config(SLUG), swarm, NOW)


def _orders(receiving: InboxStore) -> list[Item]:
    return [item for item in receiving.inbox(FRONT) if handoff_order.is_order(item)]


@pytest.mark.feature("swarm-inbox-reads-every-world")
@pytest.mark.parametrize("ended", ["lifted", "left"])
def test_a_drain_order_on_another_hive_ends_with_its_drain_or_its_master(swarm: RedisStore, ended: str) -> None:
    hive(swarm, "m2")
    hive(swarm, "spare", login="one")
    master, receiving = _seated(swarm, "m2")
    assert _drain(swarm, "yes") == [f"ordered master {master.name} off draining hive m2"]
    [order] = _orders(receiving)

    if ended == "left":
        swarm.put_agent(SLUG, replace(master, state="finished"))
    _drain(swarm, "yes" if ended == "left" else "no")

    assert receiving.get(order.id).state in CLOSED


@pytest.mark.feature("swarm-inbox-reads-every-world")
def test_a_master_already_ordered_off_its_hive_gets_no_second_order(swarm: RedisStore) -> None:
    hive(swarm, "m2")
    hive(swarm, "spare")
    master, receiving = _seated(swarm, "m2")
    text = handoff_order.ROLL.format(hive="m2", slug=SLUG)
    held = InboxStore(swarm.redis).send(handoff_order.SENDER, master.name, text)

    assert _drain(swarm, "yes") == []
    assert [item.id for item in _orders(receiving)] == [held.id]


class Ledger:
    def __init__(self, task: dict[str, Any]) -> None:
        self.task, self.priorities = task, list[str]()

    def update_task(self, slug: str, task_id: str, fields: dict[str, Any]) -> None:
        self.task.update(fields)

    def priority(self, slug: str, item: str, text: str) -> None:
        self.priorities.append(item)


@pytest.mark.feature("swarm-inbox-reads-every-world")
@WORLDS
def test_a_doc_item_report_is_sent_once_and_its_reply_recorded(swarm: RedisStore, world: str) -> None:
    _, receiving = _seated(swarm, world)
    task: dict[str, Any] = {
        "id": "t1",
        "state": "done",
        "pr_url": "https://github.com/o/r/pull/7",
        "doc_items": ["1 First"],
    }
    ledger, inbox = Ledger(task), InboxStore(swarm.redis)

    def sweep(at: int) -> list[str]:
        return doc_report.report_pass(inbox, ledger, SLUG, [task], at, FRONT)

    assert sweep(NOW) == [f"reported doc items of t1 to {FRONT}"]
    [item] = receiving.inbox(FRONT)
    assert sweep(NOW + 1_000) == []

    receiving.reply(item.id, FRONT, "Closed doc item 1")
    assert sweep(NOW + 2_000) == ["recorded the watchdog acknowledgment of t1"]
    assert task["watchdog"]["ack"] == "Closed doc item 1"
    assert ledger.priorities == []


@pytest.mark.feature("swarm-inbox-reads-every-world")
@WORLDS
def test_a_dispatcher_with_open_mail_keeps_its_seat_until_the_mail_closes(swarm: RedisStore, world: str) -> None:
    seat, receiving = _seated(swarm, world, dispatch_seat.LANE, dispatch_seat.SEAT)
    item = InboxStore(swarm.redis).send("alice", seat.seat, "Rank the checks fix up")
    doc: dict[str, Any] = {"tasks": [], "phases": [], "questions": [], "followups": [], "priorities": []}

    def run(at: int) -> list[str]:
        return dispatch_seat.run(SLUG, swarm.config(SLUG), swarm, FakeRuntime(), doc, at)

    assert run(NOW) == []
    assert item.id in dispatch_seat.refusal(SLUG, swarm.config(SLUG), swarm, doc, NOW)
    triggers = dispatch_seat.inbox_work(swarm, SLUG)
    assert [trigger["item"] for trigger in triggers] == [item.id]
    assert dispatch_seat._launch_triggers(swarm, SLUG, triggers) == triggers  # pyright: ignore[reportPrivateUsage]

    receiving.close(item.id, seat.name, "done", "ranked")
    assert dispatch_seat._launch_triggers(swarm, SLUG, triggers) == []  # pyright: ignore[reportPrivateUsage]
    assert run(NOW + 1) == [f"ended dispatcher {seat.name}: {dispatch_seat.CLOSED}"]


@pytest.mark.feature("swarm-inbox-reads-every-world")
def test_the_fresh_session_check_fails_once_a_read_or_a_close_stays_in_one_world() -> None:
    from scripts.swarm import fresh_proof

    def own_world(inbox: InboxStore) -> list[InboxStore]:
        return [inbox]

    def own_read(inbox: InboxStore, item_id: str) -> Item:
        return inbox.get(item_id)

    def own_close(inbox: InboxStore, item_id: str, closer: str, kind: str, detail: str = "") -> None:
        inbox.settle(item_id, closer, kind, detail)

    check = fresh_proof.CHECKS["inbox-every-hive"]
    assert check()
    for name, broken in (("worlds", own_world), ("receiving", own_read), ("settle_everywhere", own_close)):
        with patch.object(InboxStore, name, broken):
            assert not check()
