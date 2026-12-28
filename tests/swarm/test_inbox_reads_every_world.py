"""Swarm modules judge a message by the inbox of the hive that holds it, not by the controller's inbox alone."""

import json
from dataclasses import replace
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest

from scripts.hive import auth, handoff_order, registry
from scripts.inbox.store import CLOSED, InboxStore, Item, now_ms
from scripts.swarm import (
    affinity,
    delivery,
    dispatch_seat,
    doc_report,
    drain_watch,
    ledger_events,
    lifetime,
    master_move,
    master_retire,
    master_wake,
    tick,
)
from scripts.swarm.health.findings import Limits
from scripts.swarm.store import MASTER, AgentRecord, RedisStore, SwarmConfig
from tests.swarm.test_master_hive_failover import NOW, hive
from tests.swarm.test_quota_view import MINUTE, row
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
@WORLDS
def test_an_agent_past_its_quota_warning_on_a_closed_account_is_a_finding(swarm: RedisStore, world: str) -> None:
    agent, receiving = _seated(swarm, world, "eng", "eng-1")
    warning = InboxStore(swarm.redis).send("swarm", agent.name, "QUOTA HANDOFF WARNING")
    assert receiving.get(warning.id).state == "pending"
    swarm.redis.hset(swarm.key(SLUG, "quota-warnings"), agent.name, warning.id)
    at = max(warning.created_at, agent.started_at) + 12 * MINUTE
    receiving.redis.hset(receiving.key("item", warning.id), "created_at", at - 12 * MINUTE)
    account: dict[str, Any] = row("one", "CLOSED", 1, 40.0, 7.5)
    capacity = {"accounts": [{**account, "observed_at": at / 1000}]}
    swarm.redis.set(swarm.key(SLUG, "quota-capacity"), json.dumps(capacity))

    found = drain_watch.findings(swarm, SLUG, Limits(), at)

    assert [(finding.subject, finding.measure) for finding in found] == [(agent.name, 12)]


class Page:
    """The ledger page, keeping the operator line of each answer it shows."""

    def __init__(self) -> None:
        self.lines = list[str]()

    def relay(self, slug: str, text: str, sender: str, item_id: str, line: str) -> bool:
        self.lines.append(line)
        return True


@pytest.mark.feature("swarm-inbox-reads-every-world")
@WORLDS
def test_an_answer_reaches_the_page_with_the_operator_line_it_answers(swarm: RedisStore, world: str) -> None:
    master, receiving = _seated(swarm, world)
    inbox, page = InboxStore(swarm.redis), Page()
    line = inbox.send("operator", FRONT, "Is the deploy green?", ref=f"{SLUG}:41:m:7f3a")
    receiving.reply(line.id, master.name, "It is green")

    assert delivery.relay_to_page(inbox, SLUG, [master], page) == 1

    assert page.lines == ["m:7f3a"]


EVENTS: Any = ledger_events
URL = "https://github.com/o/r/pull/7"
RED = f"Your pull request {URL} for task t1 (Build) has red checks and no push for twenty minutes. Fix them and push."


def _noticed(swarm: RedisStore, world: str) -> tuple[AgentRecord, InboxStore, Any, Item]:
    agent, receiving = _seated(swarm, world, "eng", "eng-1")
    inbox = InboxStore(swarm.redis)
    return agent, receiving, EVENTS.Mail(inbox, swarm, SLUG), inbox.send(EVENTS.SENDER, agent.seat, RED)


@pytest.mark.feature("swarm-inbox-reads-every-world")
@WORLDS
def test_a_red_notice_stays_indexed_while_red_and_closes_once_its_pull_request_merges(
    swarm: RedisStore, world: str
) -> None:
    _, receiving, mail, notice = _noticed(swarm, world)
    mail.track_red(notice, URL)
    red = EVENTS.PullRequest("OPEN", None, 1, True, resolved=True)
    merged = EVENTS.PullRequest("MERGED", 1, 1, False)

    assert EVENTS._settle_red_notices(mail, lambda _: red) == []
    assert swarm.redis.hgetall(mail.red_index()) == {notice.id: URL}

    assert EVENTS._settle_red_notices(mail, lambda _: merged) == [f"closed the red notice {notice.id}: {URL} merged"]
    assert _closed(receiving, notice.id) == f"done: pull request {URL} merged"
    assert swarm.redis.hgetall(mail.red_index()) == {}


@pytest.mark.feature("swarm-inbox-reads-every-world")
@WORLDS
def test_an_open_red_notice_outside_the_index_is_found_where_it_lies(swarm: RedisStore, world: str) -> None:
    _, _, mail, notice = _noticed(swarm, world)

    EVENTS._backfill_red_notices(mail)

    assert swarm.redis.hgetall(mail.red_index()) == {notice.id: URL}


@pytest.mark.feature("swarm-inbox-reads-every-world")
@WORLDS
def test_a_task_notice_moves_onto_its_task_once_its_seat_holds_another(swarm: RedisStore, world: str) -> None:
    agent, receiving, mail, notice = _noticed(swarm, world)
    swarm.redis.hset(mail.task_index(), notice.id, "t1")
    comments = list[tuple[str, str]]()

    def comment(slug: str, task: str, text: str, by: str) -> None:
        comments.append((task, text))

    task = {"id": "t1", "claimed_by": "gone"}
    moved = EVENTS._move_task_notices(mail, SimpleNamespace(comment=comment), {"t1": task})

    assert moved == [f"moved {notice.id} onto tasks/t1"]
    assert comments == [("t1", RED)]
    assert _closed(receiving, notice.id) == f"done: moved onto task t1; {agent.seat} now holds another task"
    assert swarm.redis.hgetall(mail.task_index()) == {}


@pytest.mark.feature("swarm-inbox-reads-every-world")
@WORLDS
def test_an_idle_master_retires_only_once_its_mail_closed(
    swarm: RedisStore, world: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(master_retire.MINUTES, "0")
    master, receiving = _seated(swarm, world)
    waiting = InboxStore(swarm.redis).send("worker", master.name, "Work waits")
    runtime: Any = FakeRuntime()
    runtime.live.add(master.name)
    runtime.statuses[master.name] = "idle"
    ledger: Any = SimpleNamespace(events=lambda slug: [])
    at = max(now_ms(), master.started_at) + 7 * 60 * MINUTE

    assert lifetime.retire_idle_master(SLUG, swarm, ledger, runtime, {}, at) == []
    assert swarm.agents(SLUG) == [master]

    receiving.close(waiting.id, master.name, "done", "handled")
    retired = lifetime.retire_idle_master(SLUG, swarm, ledger, runtime, {}, at)
    assert retired == [f"retired {master.name} after the swarm idle limit"]


@pytest.mark.feature("swarm-inbox-reads-every-world")
@WORLDS
def test_waiting_seat_mail_wakes_a_sleeping_swarm(swarm: RedisStore, world: str) -> None:
    master, receiving = _seated(swarm, world)
    swarm.redis.set(swarm.key(SLUG, "master-retired-tasks"), "[]")
    assert lifetime.sleeping(SLUG, swarm, {})

    waiting = InboxStore(swarm.redis).send("worker", FRONT, "Work waits")
    assert not lifetime.sleeping(SLUG, swarm, {})

    receiving.close(waiting.id, master.name, "done", "handled")
    assert lifetime.sleeping(SLUG, swarm, {})


TICK: Any = tick


@pytest.mark.feature("swarm-inbox-reads-every-world")
@WORLDS
def test_an_operator_line_wakes_a_stopped_swarm_and_a_closed_doctor_cancels_it(swarm: RedisStore, world: str) -> None:
    _, receiving = _seated(swarm, world)
    plain, doctor = SimpleNamespace(template="plain"), SimpleNamespace(template=TICK.priming.TEMPLATE)
    ledger = SimpleNamespace(closed=lambda slug: True)
    assert not TICK._woken(SLUG, plain, swarm, ledger)

    line = InboxStore(swarm.redis).send("operator", FRONT, "Start again")

    assert TICK._woken(SLUG, plain, swarm, ledger)
    assert not TICK._woken(SLUG, doctor, swarm, ledger)
    assert receiving.get(line.id).state == "cancelled"


@pytest.mark.feature("swarm-inbox-reads-every-world")
@pytest.mark.parametrize("dropped", [False, True])
@WORLDS
def test_a_line_a_dead_master_took_is_told_once_and_waits_for_the_next(
    swarm: RedisStore, world: str, dropped: bool
) -> None:
    master, receiving = _seated(swarm, world)
    inbox = InboxStore(swarm.redis)
    line = inbox.send("operator", FRONT, "Is the deploy green?")
    receiving.read(line.id, master.name)
    if dropped:
        swarm.drop_agent(SLUG, master.name)
    told = list[str]()
    ledger = SimpleNamespace(notify=lambda slug, text: told.append(text))
    at = max(now_ms(), master.started_at) + TICK.STARTUP_GRACE_MS + 1

    def step() -> list[str]:
        return TICK._master_down(SLUG, swarm.config(SLUG), swarm, ledger, FakeRuntime(), at)

    assert step() == ["master down, told the operator about 1 waiting lines"]
    assert inbox.receiving(line.id).state == "pending"
    assert step() == []
    assert len(told) == 1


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
