from dataclasses import replace
from typing import Any

import pytest

import scripts.tick.steps.report  # noqa: F401
from scripts.inbox import exits, wake
from scripts.inbox.store import CLOSED, SETTLED_EXITS, InboxStore
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from scripts.swarm.tick import tick
from tests.helpers import store_seed
from tests.swarm.test_tick import FakeLedger, FakeRuntime

pytestmark = pytest.mark.unit


@pytest.fixture
def redis():
    from tests.store_double import StoreDouble

    return StoreDouble()


@pytest.mark.parametrize("seat", ["", "eng-1@sw"])
@pytest.mark.parametrize("state", ["delivered", "read"])
def test_stale_exit_settlement_leaves_transferred_work_with_the_successor(monkeypatch, redis, seat, state):
    inbox = InboxStore(redis)
    item = inbox.send("sender", "sw-eng-1", "contract")
    snapshot = inbox.inbox("sw-eng-1")
    inbox.seats.occupy("eng-1@sw", "sw-eng-2", 1)
    inbox.redirect(item.id, "swarm", "eng-1@sw", "handoff")
    getattr(inbox, "deliver" if state == "delivered" else "read")(item.id, "sw-eng-2")
    history = inbox.history(item.id)
    monkeypatch.setattr(inbox, "inbox", lambda address: snapshot)
    exits.settle(inbox, "sw-eng-1", seat, "exited")
    assert (inbox.get(item.id).address, inbox.get(item.id).state) == ("eng-1@sw", state)
    assert inbox.history(item.id) == history


@pytest.mark.parametrize("exit_text", ["finished its task and exited", "blocked its task and exited"])
def test_late_message_keeps_the_exit_outcome_after_task_reassignment(redis, exit_text):
    inbox, store = InboxStore(redis), RedisStore(redis)
    store.seats.occupy("eng-1@sw", "sw-eng-1", 1)
    exits.settle(inbox, "sw-eng-1", "", exit_text)
    store.seats.occupy("eng-1@sw", "sw-eng-2", 2)
    item = inbox.send("sender", "sw-eng-1", "late contract")
    rows = {"t1": {"claimed_by": "sw-eng-2", "state": "claimed"}}
    exits.sweep(inbox, "sw", store, lambda: rows)
    assert inbox.get(item.id).state == "cancelled"
    assert exit_text in inbox.get(item.id).reason
    [notice] = inbox.pending_items("sender")
    assert item.id in notice.text


def test_the_exit_notice_to_a_sender_is_informational(redis):
    inbox = InboxStore(redis)
    inbox.send("sender", "sw-eng-1", "contract")
    exits.settle(inbox, "sw-eng-1", "", "finished its task and exited")
    [notice] = inbox.pending_items("sender")
    assert notice.fyi is True


class ClosedAfterTheTickRead(FakeLedger):
    def state(self, slug):
        assert slug == "sw"
        doc = super().state(slug)
        snapshot = {**doc, "tasks": [dict(row) for row in doc["tasks"]]}
        self.rows["t1"]["state"] = "done"
        return snapshot


def test_the_exit_sweep_settles_from_the_live_task_state_not_the_tick_snapshot(redis):
    store, inbox = RedisStore(redis), InboxStore(redis)
    for _ in range(2):
        try:
            store.create(SwarmConfig("sw", "/repo", 0, 0))
            store.seats.occupy("eng-1@sw", "sw-eng-1", 1)
            item = inbox.send("sender", "sw-eng-1", "contract")
            ledger = ClosedAfterTheTickRead([{"id": "t1", "state": "pr", "claimed_by": "sw-eng-1"}])
            tick("sw", store, ledger, FakeRuntime(), 1_000)
            assert (inbox.get(item.id).address, inbox.get(item.id).state) == ("sw-eng-1", "cancelled")
            assert inbox.mailbox("eng-1@sw") == []
            [notice] = inbox.pending_items("sender")
            assert item.id in notice.text
        finally:
            redis.flushdb()


def test_a_live_closed_task_withdraws_late_mail_even_after_an_exit_to_the_seat_was_recorded(redis):
    inbox, store = InboxStore(redis), RedisStore(redis)
    store.seats.occupy("eng-1@sw", "sw-eng-1", 1)
    exits.settle(inbox, "sw-eng-1", "eng-1@sw", "exited")
    item = inbox.send("sender", "sw-eng-1", "late contract")
    exits.sweep(inbox, "sw", store, lambda: {"t1": {"claimed_by": "sw-eng-1", "state": "blocked"}})
    assert (inbox.get(item.id).address, inbox.get(item.id).state) == ("sw-eng-1", "cancelled")
    assert "blocked its task and exited" in inbox.get(item.id).reason


def notice_moved_to_the_seat(inbox, store):
    from scripts.gates.push_stop import TEMPLATE

    store.seats.occupy("eng-1@sw", "sw-eng-1", 1)
    item = inbox.send("swarm", "sw-eng-1", TEMPLATE)
    inbox.deliver(item.id, "sw-eng-1")
    inbox.redirect(item.id, "swarm", "eng-1@sw", "sw-eng-1 handed off its seat; moved to eng-1@sw", "sw-eng-1")
    return item


def test_the_sweep_closes_a_push_stop_notice_left_on_a_seat_by_an_agent_that_left(monkeypatch, redis, tmp_path):
    from scripts.swarm.store import AgentRecord

    monkeypatch.setenv("WORKTREE_ROOT", str(tmp_path))
    inbox, store = InboxStore(redis), RedisStore(redis)
    item = notice_moved_to_the_seat(inbox, store)
    store.put_agent("sw", AgentRecord(name="sw-eng-2", lane="eng", task="t2", seat="eng-1@sw"))
    store.seats.occupy("eng-1@sw", "sw-eng-2", item.created_at + 1)
    exits.sweep(inbox, "sw", store, dict)
    closed = inbox.get(item.id)
    assert (closed.address, closed.state) == ("eng-1@sw", "done")
    assert (
        closed.reason
        == "done: sw-eng-1 left its seat; its worktree was not found, so whether its branch was pushed is unknown"
    )
    assert [item.id for item in inbox.mailbox("sw-eng-2") if item.state != "done"] == []


def test_the_sweep_closes_a_seat_notice_a_live_successor_already_received(monkeypatch, redis, tmp_path):
    from scripts.swarm.store import AgentRecord

    monkeypatch.setenv("WORKTREE_ROOT", str(tmp_path))
    inbox, store = InboxStore(redis), RedisStore(redis)
    item = notice_moved_to_the_seat(inbox, store)
    store.put_agent("sw", AgentRecord(name="sw-eng-2", lane="eng", task="t2", seat="eng-1@sw"))
    store.seats.occupy("eng-1@sw", "sw-eng-2", item.created_at + 1)
    inbox.redirect(item.id, "swarm", "eng-1@sw", "moved again", "eng-1@sw")
    inbox.deliver(item.id, "sw-eng-2")
    exits.sweep(inbox, "sw", store, dict)
    assert (
        inbox.get(item.id).reason
        == "done: sw-eng-1 left its seat; its worktree was not found, so whether its branch was pushed is unknown"
    )


def test_the_sweep_closes_a_seat_notice_a_live_successor_received_first(monkeypatch, redis, tmp_path):
    from scripts.gates.push_stop import TEMPLATE
    from scripts.swarm.store import AgentRecord

    monkeypatch.setenv("WORKTREE_ROOT", str(tmp_path))
    inbox, store = InboxStore(redis), RedisStore(redis)
    store.seats.occupy("eng-1@sw", "sw-eng-1", 1)
    item = inbox.send("swarm", "sw-eng-1", TEMPLATE)
    inbox.redirect(item.id, "swarm", "eng-1@sw", "sw-eng-1 handed off its seat", "sw-eng-1")
    store.put_agent("sw", AgentRecord(name="sw-eng-2", lane="eng", task="t2", seat="eng-1@sw"))
    store.seats.occupy("eng-1@sw", "sw-eng-2", item.created_at + 1)
    inbox.deliver(item.id, "sw-eng-2")
    exits.sweep(inbox, "sw", store, dict)
    assert inbox.get(item.id).reason == (
        "done: sw-eng-1 left its seat; its worktree was not found, so whether its branch was pushed is unknown"
    )


def test_the_sweep_leaves_a_seat_notice_open_while_its_agent_is_live(monkeypatch, redis, tmp_path):
    from scripts.swarm.store import AgentRecord

    monkeypatch.setenv("WORKTREE_ROOT", str(tmp_path))
    inbox, store = InboxStore(redis), RedisStore(redis)
    item = notice_moved_to_the_seat(inbox, store)
    store.put_agent("sw", AgentRecord(name="sw-eng-1", lane="eng", task="t1", seat="eng-1@sw"))
    exits.sweep(inbox, "sw", store, dict)
    assert inbox.get(item.id).state == "pending"


def test_the_sweep_names_the_occupant_a_seat_notice_nobody_received_was_sent_to(monkeypatch, redis, tmp_path):
    import subprocess

    from scripts.gates.push_stop import TEMPLATE

    tree = tmp_path / "repo" / "sw-eng-1"
    tree.mkdir(parents=True)
    for args in (("init", "-q", "-b", "sw-eng-1"), ("commit", "-q", "--allow-empty", "-m", "work")):
        subprocess.run(["git", "-C", str(tree), "-c", "user.name=t", "-c", "user.email=t@e", *args], check=True)
    monkeypatch.setenv("WORKTREE_ROOT", str(tmp_path))
    inbox, store = InboxStore(redis), RedisStore(redis)
    store.seats.occupy("eng-1@sw", "sw-eng-0", 1)
    other = inbox.send("sender", "eng-1@sw", "contract")
    item = inbox.send("swarm", "eng-1@sw", TEMPLATE)
    store.seats.occupy("eng-1@sw", "sw-eng-1", item.created_at)
    store.seats.occupy("eng-1@sw", "sw-eng-2", item.created_at + 1)
    exits.sweep(inbox, "sw", store, dict)
    assert inbox.get(item.id).reason == "done: sw-eng-1 left its seat; its branch sw-eng-1 was not pushed"
    assert inbox.get(other.id).state == "pending"


def test_the_sweep_closes_a_seat_notice_sent_before_any_occupant_as_unknown(monkeypatch, redis, tmp_path):
    from scripts.gates.push_stop import TEMPLATE

    monkeypatch.setenv("WORKTREE_ROOT", str(tmp_path))
    inbox, store = InboxStore(redis), RedisStore(redis)
    item = inbox.send("swarm", "eng-1@sw", TEMPLATE)
    store.seats.occupy("eng-1@sw", "sw-eng-1", item.created_at + 1)
    exits.sweep(inbox, "sw", store, dict)
    assert inbox.get(item.id).reason == f"done: {exits.UNKNOWN_OWNER}"


def test_the_sweep_closes_a_wait_ended_notice_left_on_a_seat_by_an_agent_that_left(redis):
    from scripts.swarm.store import AgentRecord

    inbox, store = InboxStore(redis), RedisStore(redis)
    store.seats.occupy("eng-1@sw", "sw-eng-1", 1)
    answered = inbox.send("master@sw", "eng-1@sw", "which branch?")
    inbox.close(answered.id, "sw-eng-1", "done", "answered on the ledger")
    text = "Your wait on checks on https://x/pull/1, now red has ended. Pick task t1 back up: agentihooks swarm sw done"
    notice = inbox.send("swarm", "eng-1@sw", text)
    other = inbox.send("master@sw", "eng-1@sw", "Your wait on the master has ended. Pick task t1 back up: then?")
    inbox.deliver(notice.id, "sw-eng-1")
    store.put_agent("sw", AgentRecord(name="sw-eng-2", lane="eng", task="t2", seat="eng-1@sw"))
    store.seats.occupy("eng-1@sw", "sw-eng-2", notice.created_at + 1)
    exits.sweep(inbox, "sw", store, dict)
    closed = inbox.get(notice.id)
    assert (closed.state, closed.reason) == ("done", "done: sw-eng-1 left its seat before picking task t1 back up")
    assert inbox.get(other.id).state == "pending"


def test_the_sweep_leaves_a_wait_ended_notice_open_while_its_agent_is_live(redis):
    from scripts.swarm.store import AgentRecord

    inbox, store = InboxStore(redis), RedisStore(redis)
    store.seats.occupy("eng-1@sw", "sw-eng-1", 1)
    notice = inbox.send("swarm", "eng-1@sw", "Your wait on task t2, now done has ended. Pick task t1 back up: done")
    store.put_agent("sw", AgentRecord(name="sw-eng-1", lane="eng", task="t1", seat="eng-1@sw"))
    exits.sweep(inbox, "sw", store, dict)
    assert inbox.get(notice.id).state == "pending"


def test_the_sweep_closes_a_gone_agents_wait_notice_after_a_live_agents_on_the_same_seat(monkeypatch, redis):
    from scripts.inbox import store as inbox_store
    from scripts.swarm.store import AgentRecord

    clock = iter(range(100, 200))
    monkeypatch.setattr(inbox_store, "now_ms", lambda: next(clock))
    inbox, store = InboxStore(redis), RedisStore(redis)
    store.seats.occupy("eng-1@sw", "sw-eng-1", 1)
    live = inbox.send("swarm", "eng-1@sw", "Your wait on task t2, now done has ended. Pick task t1 back up: done")
    store.seats.occupy("eng-1@sw", "sw-eng-2", live.created_at + 1)
    gone = inbox.send("swarm", "eng-1@sw", "Your wait on task t3, now done has ended. Pick task t4 back up: done")
    store.seats.occupy("eng-1@sw", "sw-eng-1", gone.created_at + 1)
    store.put_agent("sw", AgentRecord(name="sw-eng-1", lane="eng", task="t1", seat="eng-1@sw"))
    exits.sweep(inbox, "sw", store, dict)
    assert inbox.get(live.id).state == "pending"
    assert inbox.get(gone.id).reason == "done: sw-eng-2 left its seat before picking task t4 back up"


def test_exit_sweep_reads_only_unsettled_mail(redis, monkeypatch):
    store, inbox = RedisStore(redis), InboxStore(redis)
    store.create(SwarmConfig("sw", "/repo", 1, 0))
    store.seats.occupy("eng-1@sw", "sw-eng-1", 1)
    closed = inbox.send("sender", "sw-eng-1", "finished work")
    inbox.close(closed.id, "sw-eng-1", "done", "finished")
    pending = inbox.send("sender", "sw-eng-1", "work remains")
    read = inbox.send("sender", "sw-eng-1", "read work remains")
    inbox.read(read.id, "sw-eng-1")
    seen = []
    original = inbox.get

    def get(item_id):
        seen.append(item_id)
        return original(item_id)

    monkeypatch.setattr(inbox, "get", get)
    exits.sweep(inbox, "sw", store, lambda: {})
    assert closed.id not in seen
    assert original(pending.id).address == "eng-1@sw"
    assert original(read.id).address == "eng-1@sw"
    assert original(read.id).state == "pending"


def test_live_peer_mail_sweep_does_not_read_closed_history(redis, monkeypatch):
    from scripts.swarm.store import AgentRecord

    store, inbox = RedisStore(redis), InboxStore(redis)
    store.put_agent("sw", AgentRecord(name="sw-eng-1", lane="eng", task="t1", seat="eng-1@sw"))
    store.seats.occupy("eng-1@sw", "sw-eng-1", 1)
    closed = inbox.send("sender", "eng-1@sw", "finished", task="old")
    inbox.close(closed.id, "sw-eng-1", "done", "finished")
    live = inbox.send("sender", "eng-1@sw", "work", task="t1")
    inbox.deliver(live.id, "sw-eng-1")
    seen = []
    get = inbox.get

    def read(item_id):
        seen.append(item_id)
        return get(item_id)

    monkeypatch.setattr(inbox, "get", read)
    exits.sweep(inbox, "sw", store, dict)
    assert closed.id not in seen
    assert get(live.id).state == "delivered"


@pytest.mark.parametrize("state", ["delivered", "read", "redirected"])
def test_the_sweep_settles_departed_peer_task_mail_after_seat_reassignment(redis, state):
    from scripts.swarm.store import AgentRecord

    inbox, store = InboxStore(redis), RedisStore(redis)
    departed = AgentRecord(name="sw-eng-1", lane="eng", task="t1", seat="eng-1@sw")
    peer = AgentRecord(name="sw-eng-3", lane="eng", task="t3", seat="eng-2@sw")
    successor = AgentRecord(name="sw-eng-2", lane="eng", task="t2", seat="eng-1@sw")
    for agent in (departed, peer):
        store_seed.record_launch(store, "sw", agent, "started")
    store.seats.occupy(departed.seat, departed.name, 1)
    item = inbox.send(peer.name, departed.seat, "Please tell me when your branch is pushed.", task="t1")
    inbox.deliver(item.id, departed.name)
    if state == "read":
        inbox.read(item.id, departed.name)
    elif state == "redirected":
        inbox.redirect(item.id, "swarm", departed.seat, "receiver handed off", departed.seat)
    general = inbox.send("master@sw", departed.seat, "Keep this for the next occupant.")
    store.put_agent("sw", successor)
    store.seats.occupy(successor.seat, successor.name, item.created_at + 1)
    exits.sweep(inbox, "sw", store, dict)
    closed = inbox.get(item.id)
    assert closed.state == "cancelled"
    assert closed.reason == "cancelled: sw-eng-1 left its seat and task t1 before closing it"
    assert inbox.get(general.id).state == "pending"
    assert inbox.history(item.id)[-1]["by"] == "swarm"
    notices = inbox.inbox(peer.name)
    assert len(notices) == 1
    assert notices[0].fyi
    assert notices[0].text == (
        f"sw-eng-1 left its seat and task t1 before closing your message {item.id}: "
        "Please tell me when your branch is pushed.. "
        "It is closed; send it to whoever carries that work on if it still matters."
    )
    exits.sweep(inbox, "sw", store, dict)
    assert len(inbox.inbox(peer.name)) == 1


@pytest.mark.parametrize(
    "retained",
    [
        "same task",
        "live receiver",
        "unknown sender",
        "master sender",
        "information",
        "unknown task",
        "empty seat",
        "closed",
    ],
)
def test_the_sweep_keeps_peer_mail_that_still_belongs_to_the_seat(redis, retained):
    from scripts.swarm.store import AgentRecord

    inbox, store = InboxStore(redis), RedisStore(redis)
    departed = AgentRecord(name="sw-eng-1", lane="eng", task="t1", seat="eng-1@sw")
    peer = AgentRecord(name="sw-eng-3", lane="eng", task="master" if retained == "master sender" else "t3")
    if retained != "unknown task":
        store_seed.record_launch(store, "sw", departed, "started")
    if retained != "unknown sender":
        store_seed.record_launch(store, "sw", peer, "started")
    store.seats.occupy(departed.seat, departed.name, 1)
    item = inbox.send(
        peer.name,
        departed.seat,
        "Keep this message.",
        fyi=retained == "information",
        task="" if retained in ("unknown sender", "master sender", "unknown task") else "t1",
    )
    if retained != "unreceived":
        inbox.deliver(item.id, departed.name)
    if retained == "closed":
        inbox.close(item.id, departed.name, "done", "answered on the ledger")
    before = inbox.get(item.id)
    if retained == "live receiver":
        store.put_agent("sw", departed)
    else:
        successor = AgentRecord(
            name="sw-eng-2",
            lane="eng",
            task="t1" if retained == "same task" else "t2",
            seat="" if retained == "empty seat" else departed.seat,
        )
        store.put_agent("sw", successor)
        store.seats.occupy(departed.seat, successor.name, item.created_at + 1)
    exits.sweep(inbox, "sw", store, dict)
    after = inbox.get(item.id)
    if retained in ("live receiver", "unreceived", "closed"):
        assert after == before
    else:
        assert (after.address, after.state) == (departed.seat, "pending")
    assert inbox.inbox(peer.name) == []


def test_the_sweep_returns_general_peer_mail_a_departed_agent_took_to_its_seat(redis):
    from scripts.swarm.store import AgentRecord

    inbox, store = InboxStore(redis), RedisStore(redis)
    store.seats.occupy("eng-1@sw", "sw-eng-1", 1)
    general = inbox.send("sw-eng-3", "eng-1@sw", "Carry this shared seat rule to the next occupant.")
    inbox.deliver(general.id, "sw-eng-1")
    legacy = inbox.send("sw-eng-3", "eng-1@sw", "Legacy seat mail.")
    redis.hdel(inbox.key("item", legacy.id), "task")
    inbox.deliver(legacy.id, "sw-eng-1")
    store.put_agent("sw", AgentRecord(name="sw-eng-2", lane="eng", task="t2", seat="eng-1@sw"))
    store.seats.occupy("eng-1@sw", "sw-eng-2", general.created_at + 1)
    exits.sweep(inbox, "sw", store, dict)
    assert inbox.get(general.id).state == "pending"
    assert inbox.get(legacy.id).task == ""
    assert inbox.get(legacy.id).state == "pending"
    assert inbox.inbox("sw-eng-3") == []


@pytest.mark.parametrize("receiver_state", ["delivered", "read"])
def test_the_sweep_keeps_task_mail_taken_up_by_the_live_successor(redis, receiver_state):
    from scripts.swarm.store import AgentRecord

    inbox, store = InboxStore(redis), RedisStore(redis)
    store.seats.occupy("eng-1@sw", "sw-eng-1", 1)
    item = inbox.send("sw-eng-3", "eng-1@sw", "Finish the old work.", task="t1")
    inbox.deliver(item.id, "sw-eng-1")
    inbox.redirect(item.id, "swarm", "eng-1@sw", "handed off", "eng-1@sw")
    store.put_agent("sw", AgentRecord(name="sw-eng-2", lane="eng", task="t2", seat="eng-1@sw"))
    store.seats.occupy("eng-1@sw", "sw-eng-2", item.created_at + 1)
    if receiver_state == "read":
        inbox.read(item.id, "sw-eng-2")
    else:
        inbox.deliver(item.id, "sw-eng-2")
    exits.sweep(inbox, "sw", store, dict)
    assert inbox.get(item.id).state == receiver_state
    assert inbox.inbox("sw-eng-3") == []


def test_the_sweep_continues_past_retained_mail_and_finished_or_unseated_agents(redis):
    from scripts.swarm.store import AgentRecord

    inbox, store = InboxStore(redis), RedisStore(redis)
    store.put_agent("sw", AgentRecord(name="sw-eng-0", lane="eng", task="t0", seat="eng-0@sw", state="finished"))
    store.put_agent("sw", AgentRecord(name="sw-ci-1", lane="ci", task="t0"))
    store.seats.occupy("eng-1@sw", "sw-eng-1", 1)
    general = inbox.send("sw-eng-3", "eng-1@sw", "General seat mail.")
    unreceived = inbox.send("sw-eng-3", "eng-1@sw", "New task mail.", task="t1")
    read = inbox.send("sw-eng-3", "eng-1@sw", "Read without delivery.", task="t1")
    inbox.read(read.id, "sw-eng-1")
    store.put_agent("sw", AgentRecord(name="sw-eng-2", lane="eng", task="t2", seat="eng-1@sw"))
    store.seats.occupy("eng-1@sw", "sw-eng-2", read.created_at + 1)
    exits.sweep(inbox, "sw", store, dict)
    assert inbox.get(general.id).state == "pending"
    assert inbox.get(unreceived.id).state == "cancelled"
    assert inbox.get(read.id).state == "cancelled"
    assert inbox.get(read.id).reason == "cancelled: sw-eng-1 left its seat and task t1 before closing it"


def test_a_message_moved_during_the_sweep_is_kept_and_its_sender_is_not_told(redis, monkeypatch):
    from scripts.swarm.store import AgentRecord

    inbox, store = InboxStore(redis), RedisStore(redis)
    store.seats.occupy("eng-1@sw", "sw-eng-1", 1)
    item = inbox.send("sw-eng-3", "eng-1@sw", "Finish the old work.", task="t1")
    inbox.deliver(item.id, "sw-eng-1")
    store.put_agent("sw", AgentRecord(name="sw-eng-2", lane="eng", task="t2", seat="eng-1@sw"))
    store.seats.occupy("eng-1@sw", "sw-eng-2", item.created_at + 1)
    withdraw = inbox.withdraw

    def move_then_withdraw(item_id, by, reason, expected_address="", expected_receiver="", **owed):
        inbox.redirect(item_id, "sw-eng-2", "eng-2@sw", "work moved", "eng-1@sw")
        return withdraw(item_id, by, reason, expected_address, expected_receiver, **owed)

    monkeypatch.setattr(inbox, "withdraw", move_then_withdraw)
    exits.sweep(inbox, "sw", store, dict)
    assert inbox.get(item.id).address == "eng-2@sw"
    assert inbox.get(item.id).state == "pending"
    assert inbox.inbox("sw-eng-3") == []


def test_a_successor_receiving_during_the_sweep_keeps_the_message(redis, monkeypatch):
    from scripts.swarm.store import AgentRecord

    inbox, store = InboxStore(redis), RedisStore(redis)
    store.seats.occupy("eng-1@sw", "sw-eng-1", 1)
    item = inbox.send("sw-eng-3", "eng-1@sw", "Finish the old work.", task="t1")
    inbox.deliver(item.id, "sw-eng-1")
    store.put_agent("sw", AgentRecord(name="sw-eng-2", lane="eng", task="t2", seat="eng-1@sw"))
    store.seats.occupy("eng-1@sw", "sw-eng-2", item.created_at + 1)
    withdraw = inbox.withdraw

    def receive_then_withdraw(*args, **kwargs):
        inbox.read(item.id, "sw-eng-2")
        return withdraw(*args, **kwargs)

    monkeypatch.setattr(inbox, "withdraw", receive_then_withdraw)
    exits.sweep(inbox, "sw", store, dict)
    assert inbox.get(item.id).state == "read"
    assert inbox.inbox("sw-eng-3") == []


def test_task_mail_waits_until_a_live_successor_takes_the_seat(redis):
    from scripts.swarm.store import AgentRecord

    inbox, store = InboxStore(redis), RedisStore(redis)
    store.seats.occupy("eng-1@sw", "sw-eng-1", 1)
    item = inbox.send("sw-eng-3", "eng-1@sw", "Finish the old work.", task="t1")
    inbox.deliver(item.id, "sw-eng-1")
    store.put_agent("sw", AgentRecord(name="sw-eng-2", lane="eng", task="t2", seat="eng-1@sw", state="finished"))
    store.seats.occupy("eng-1@sw", "sw-eng-2", item.created_at + 1)
    exits.sweep(inbox, "sw", store, dict)
    assert inbox.get(item.id).state == "pending"
    assert inbox.inbox("sw-eng-3") == []


def test_withdraw_without_an_address_guard_cancels_the_open_message(redis):
    inbox = InboxStore(redis)
    item = inbox.send("alice", "bob", "Review this work.")
    closed = inbox.withdraw(item.id, "swarm", "cancelled: nobody takes the work")
    assert closed.state == "cancelled"
    assert closed.reason == "cancelled: nobody takes the work"
    assert inbox.get(item.id).state == "cancelled"


@pytest.mark.parametrize("receiver", ["bob", "XXXX"])
def test_withdraw_requires_a_recorded_receipt_for_the_expected_receiver(redis, receiver):
    inbox = InboxStore(redis)
    item = inbox.send("alice", receiver, "Review this work.")
    assert inbox.withdraw(item.id, "swarm", "cancelled: receiver left", expected_receiver=receiver) is None
    assert inbox.get(item.id).state == "pending"


def test_unreceived_task_mail_is_not_cancelled_as_a_new_occupant_receives_it(redis, monkeypatch):
    from scripts.swarm.store import AgentRecord

    inbox, store = InboxStore(redis), RedisStore(redis)
    store.put_agent("sw", AgentRecord(name="sw-eng-2", lane="eng", task="t2", seat="eng-1@sw"))
    store.seats.occupy("eng-1@sw", "sw-eng-2", 1)
    item = inbox.send("sw-eng-3", "eng-1@sw", "Finish old work.", task="t1")
    withdraw = inbox.withdraw

    def receive_then_withdraw(*args, **kwargs):
        store.seats.occupy("eng-1@sw", "XXXX", item.created_at + 1)
        inbox.read(item.id, "XXXX")
        return withdraw(*args, **kwargs)

    monkeypatch.setattr(inbox, "withdraw", receive_then_withdraw)
    exits.sweep(inbox, "sw", store, dict)
    assert inbox.get(item.id).state == "read"
    assert inbox.inbox("sw-eng-3") == []


def test_the_sweep_skips_a_settled_agent_until_mail_reaches_it_again(redis, monkeypatch):
    store, inbox = RedisStore(redis), InboxStore(redis)
    store.create(SwarmConfig("sw", "/repo", 1, 0))
    store.seats.occupy("eng-1@sw", "sw-eng-1", 1)
    settled, settle = [], exits.settle
    monkeypatch.setattr(exits, "settle", lambda inbox, name, *rest: settled.append(name) or settle(inbox, name, *rest))
    exits.sweep(inbox, "sw", store, dict)
    exits.sweep(inbox, "sw", store, dict)
    assert settled == ["sw-eng-1"]
    assert store.seats.exit_of("sw-eng-1") == {"seat": "eng-1@sw", "reason": "exited", "generation": 1}
    late = inbox.send("sender", "sw-eng-1", "late contract")
    exits.sweep(inbox, "sw", store, dict)
    exits.sweep(inbox, "sw", store, dict)
    assert settled == ["sw-eng-1", "sw-eng-1"]
    assert (inbox.get(late.id).address, inbox.get(late.id).state) == ("eng-1@sw", "pending")


def test_the_sweep_reads_the_swarms_seats_once(redis, monkeypatch):
    store, inbox = RedisStore(redis), InboxStore(redis)
    store.create(SwarmConfig("sw", "/repo", 0, 0))
    store.seats.occupy("eng-1@sw", "sw-eng-1", 1)
    reads, page = [], store.seats.exits_page
    monkeypatch.setattr(store.seats, "exits_page", lambda slug: reads.append(slug) or page(slug))
    monkeypatch.setattr(store.seats, "agent_seats", lambda slug: pytest.fail("every seated name"))
    exits.sweep(inbox, "sw", store, dict)
    assert reads == ["sw"]


@pytest.mark.parametrize("admission", ["agents", "tasks"])
def test_the_sweep_keeps_a_member_admitted_while_it_reads_live_state(redis, monkeypatch, admission):
    from scripts.inbox.recipient import empty_seat
    from scripts.swarm.store import AgentRecord

    store, inbox = RedisStore(redis), InboxStore(redis)
    store.create(SwarmConfig("sw", "/repo", 1, 0))
    name = store.next_name("sw", "eng")
    seat = "eng-1@sw"
    agents = store.agents

    def place_member():
        store.start_execution("sw", AgentRecord(name, "eng", "task", seat=seat, hive="member"))
        store.seats.occupy(seat, name, 1)

    def read_agents(slug):
        snapshot = agents(slug)
        place_member()
        monkeypatch.setattr(store, "agents", agents)
        return snapshot

    def read_tasks():
        if admission == "tasks":
            place_member()
        return {}

    if admission == "agents":
        monkeypatch.setattr(store, "agents", read_agents)
    exits.sweep(inbox, "sw", store, read_tasks)
    assert store.seats.exit_of(name) == {}
    assert empty_seat(inbox, "host", seat) == {}
    message = inbox.send("host", seat, "hello from the host")
    assert [item.id for item in inbox.mailbox(name)] == [message.id]


def test_mail_passed_to_a_gone_successor_master_reaches_the_live_one_in_the_same_sweep(redis):
    from scripts.swarm.naming import NameRegistry
    from scripts.swarm.store import AgentRecord

    store, inbox = RedisStore(redis), InboxStore(redis)
    store.create(SwarmConfig("sw", "/repo", 0, 0))
    names = NameRegistry(redis)
    names.mint_code("sw", "sw", "/repo")
    first, second, live = (names.next("sw", "master") for _ in range(3))
    for at, name in enumerate((first, second, live), 1):
        store.seats.occupy("master@sw", name, at)
    store.put_agent("sw", AgentRecord(name=live, lane="master", task="master", seat="master@sw"))
    exits.sweep(inbox, "sw", store, dict)
    item = inbox.send("sender", first, "late")
    exits.sweep(inbox, "sw", store, dict)
    assert inbox.get(item.id).address == live


def test_a_master_leaving_before_its_successor_spawns_keeps_its_own_mail_waiting(redis: object) -> None:
    from scripts.swarm.naming import NameRegistry

    inbox = InboxStore(redis)
    names = NameRegistry(redis)
    names.mint_code("sw", "sw", "/repo")
    master = names.next("sw", "master")
    item = inbox.send("sender", master, "for the next master")
    assert inbox.get(item.id).address == master
    exits.settle(inbox, master, "", "retired")
    assert (inbox.get(item.id).address, inbox.get(item.id).state) == (master, "pending")
    assert inbox.pending_items("sender") == []


@pytest.mark.parametrize(
    ("state", "exit_text"), [("done", "finished its task and exited"), ("blocked", "blocked its task and exited")]
)
def test_the_sweep_settles_a_closed_tasks_agent_with_its_task_outcome(redis, state, exit_text):
    store, inbox = RedisStore(redis), InboxStore(redis)
    store.create(SwarmConfig("sw", "/repo", 0, 0))
    store.seats.occupy("eng-1@sw", "sw-eng-1", 1)
    item = inbox.send("sender", "sw-eng-1", "contract")
    exits.sweep(inbox, "sw", store, lambda: {"t1": {"claimed_by": "sw-eng-1", "state": state}})
    assert store.seats.exit_of("sw-eng-1") == {"seat": "", "reason": exit_text, "generation": 1}
    assert inbox.get(item.id).state == "cancelled"
    assert inbox.get(item.id).reason == f"cancelled: sw-eng-1 {exit_text} before closing it"


def test_a_sweep_of_settled_agents_reads_the_open_index_once_per_settle_step(redis, monkeypatch):
    store, inbox = RedisStore(redis), InboxStore(redis)
    store.create(SwarmConfig("sw", "/repo", 0, 0))
    for n in (1, 2, 3):
        store.seats.occupy(f"eng-{n}@sw", f"sw-eng-{n}", n)
    exits.sweep(inbox, "sw", store, dict)
    reads, quiet = [], inbox.quiet
    monkeypatch.setattr(inbox, "quiet", lambda names: reads.append(sorted(names)) or quiet(names))
    exits.sweep(inbox, "sw", store, dict)
    assert reads == [
        ["sw-eng-1", "sw-eng-2", "sw-eng-3"],
        ["sw-eng-1", "sw-eng-2", "sw-eng-3"],
        ["eng-1@sw", "eng-2@sw", "eng-3@sw"],
    ]


def test_the_sweep_does_not_open_a_quiet_seat_but_still_settles_a_live_one(monkeypatch, redis, tmp_path):
    from scripts.swarm.store import AgentRecord

    monkeypatch.setenv("WORKTREE_ROOT", str(tmp_path))
    inbox, store = InboxStore(redis), RedisStore(redis)
    item = notice_moved_to_the_seat(inbox, store)
    store.put_agent("sw", AgentRecord(name="sw-eng-1", lane="eng", task="t1", seat="eng-1@sw"))
    quiet_seats = [f"eng-{n}@sw" for n in range(2, 22)]
    for n in range(2, 22):
        store.seats.occupy(f"eng-{n}@sw", f"sw-eng-{n}", n)
        store.put_agent("sw", AgentRecord(name=f"sw-eng-{n}", lane="eng", task=f"t{n}", seat=f"eng-{n}@sw"))
    exits.sweep(inbox, "sw", store, dict)
    store.drop_agent("sw", "sw-eng-1")
    rows, read = [], inbox._listed_at
    monkeypatch.setattr(inbox, "_listed_at", lambda owners: rows.extend(owners.values()) or read(owners))
    monkeypatch.setattr(inbox, "open_items", lambda address: pytest.fail(f"{address} was read alone"))
    exits.sweep(inbox, "sw", store, dict)
    assert set(quiet_seats).isdisjoint(rows)
    assert "eng-1@sw" in rows
    assert inbox.get(item.id).state == "done"


def test_each_gone_agent_is_settled_once_per_sweep(redis, monkeypatch):
    store, inbox = RedisStore(redis), InboxStore(redis)
    store.create(SwarmConfig("sw", "/repo", 0, 0))
    for n in (1, 2, 3):
        store.seats.occupy(f"eng-{n}@sw", f"sw-eng-{n}", n)
    settled, settle = [], exits.settle
    monkeypatch.setattr(exits, "settle", lambda inbox, name, *rest: settled.append(name) or settle(inbox, name, *rest))
    exits.sweep(inbox, "sw", store, dict)
    assert sorted(settled) == ["sw-eng-1", "sw-eng-2", "sw-eng-3"]


def seat_notice_taken(inbox, store, state):
    store.create(SwarmConfig("sw", "/repo", 1, 0))
    store.seats.occupy("eng-1@sw", "sw-eng-1", 1)
    item = inbox.send("swarm", "eng-1@sw", "intent check for task t1", ref="tasks/t1")
    inbox.deliver(item.id, "sw-eng-1")
    if state == "confirmed":
        inbox.confirm(item.id, "sw-eng-1")
    elif state == "read":
        inbox.read(item.id, "sw-eng-1")
    return item


@pytest.mark.parametrize("state", ["delivered", "confirmed", "read"])
@pytest.mark.parametrize("path", ["settle", "sweep"])
def test_a_finished_agent_leaves_no_seat_mail_it_took_open(redis, state, path):
    inbox, store = InboxStore(redis), RedisStore(redis)
    item = seat_notice_taken(inbox, store, state)
    if path == "settle":
        exits.settle(inbox, "sw-eng-1", "", "finished its task and exited")
    else:
        exits.sweep(inbox, "sw", store, lambda: {"t1": {"claimed_by": "sw-eng-1", "state": "done"}})
    settled = inbox.get(item.id)
    assert settled.state in CLOSED
    assert "sw-eng-1 finished its task and exited" in settled.reason
    assert inbox.pending_items("swarm") == []


@pytest.mark.parametrize("state", ["delivered", "confirmed", "read"])
def test_a_handing_off_agent_returns_the_seat_mail_it_took_to_its_next_occupant(redis, state):
    inbox, store = InboxStore(redis), RedisStore(redis)
    item = seat_notice_taken(inbox, store, state)
    exits.settle(inbox, "sw-eng-1", "eng-1@sw", "handed off its seat")
    assert (inbox.get(item.id).address, inbox.get(item.id).state) == ("eng-1@sw", "pending")
    assert inbox.pending_mail("sw-eng-1") == []
    store.seats.occupy("eng-1@sw", "sw-eng-2", 2)
    assert [mail.id for mail in inbox.pending_mail("sw-eng-2")] == [item.id]


def test_seat_mail_another_life_took_stays_with_it_when_an_agent_exits(redis):
    inbox, store = InboxStore(redis), RedisStore(redis)
    store.seats.occupy("eng-1@sw", "sw-eng-1", 1)
    store.seats.occupy("eng-1@sw", "sw-eng-2", 2)
    item = inbox.send("swarm", "eng-1@sw", "intent check for task t1", ref="tasks/t1")
    inbox.deliver(item.id, "sw-eng-2")
    exits.settle(inbox, "sw-eng-1", "", "finished its task and exited")
    assert inbox.get(item.id).state == "delivered"


def test_a_handing_off_agent_never_takes_its_own_mail_moved_to_its_seat(redis):
    inbox, store = InboxStore(redis), RedisStore(redis)
    store.seats.occupy("eng-1@sw", "sw-eng-1", 1)
    item = inbox.send("sender", "sw-eng-1", "contract")
    inbox.deliver(item.id, "sw-eng-1")
    exits.settle(inbox, "sw-eng-1", "eng-1@sw", "handed off its seat")
    assert inbox.pending_mail("sw-eng-1") == []
    store.seats.occupy("eng-1@sw", "sw-eng-2", 2)
    assert [mail.id for mail in inbox.pending_mail("sw-eng-2")] == [item.id]


def test_a_life_resumed_into_its_seat_takes_seat_mail_again(redis):
    inbox, store = InboxStore(redis), RedisStore(redis)
    store.seats.occupy("eng-1@sw", "sw-eng-1", 1)
    exits.settle(inbox, "sw-eng-1", "eng-1@sw", "stopped")
    item = inbox.send("sender", "eng-1@sw", "contract")
    assert inbox.pending_mail("sw-eng-1") == []
    store.seats.occupy("eng-1@sw", "sw-eng-1", 2)
    assert [mail.id for mail in inbox.pending_mail("sw-eng-1")] == [item.id]


def test_a_resumed_life_that_hands_off_again_never_takes_its_moved_mail(redis):
    inbox, store = InboxStore(redis), RedisStore(redis)
    store.seats.occupy("eng-1@sw", "sw-eng-1", 1)
    exits.settle(inbox, "sw-eng-1", "eng-1@sw", "stopped")
    store.seats.occupy("eng-1@sw", "sw-eng-1", 2)
    item = inbox.send("sender", "sw-eng-1", "contract")
    exits.settle(inbox, "sw-eng-1", "eng-1@sw", "handed off its seat")
    assert inbox.pending_mail("sw-eng-1") == []
    assert store.seats.exit_of("sw-eng-1")["reason"] == "handed off its seat"
    store.seats.occupy("eng-1@sw", "sw-eng-2", 3)
    assert [mail.id for mail in inbox.pending_mail("sw-eng-2")] == [item.id]


def test_swarm_done_settles_the_seat_mail_its_agent_took(redis):
    from scripts.swarm import cli
    from scripts.swarm.store import AgentRecord

    inbox, store = InboxStore(redis), RedisStore(redis)
    item = seat_notice_taken(inbox, store, "confirmed")
    agent = AgentRecord(name="sw-eng-1", lane="eng", task="t1", seat="eng-1@sw")
    store.put_agent("sw", agent)
    cli._retire(store, "sw", agent, "finished its task and exited")
    assert inbox.get(item.id).state == "cancelled"
    assert "sw-eng-1 finished its task and exited" in inbox.get(item.id).reason


@pytest.mark.parametrize("seat", ["", "eng-1@sw"])
def test_a_quota_notice_ends_with_the_life_it_was_sent_to(redis, seat):
    from scripts.swarm.quota_notice import HANDOFF, HURRY

    inbox, store = InboxStore(redis), RedisStore(redis)
    store.seats.occupy("eng-1@sw", "sw-eng-1", 1)
    hurry = inbox.send("swarm", "sw-eng-1", HURRY)
    handoff = inbox.send("swarm", "sw-eng-1", HANDOFF.format(slug="sw"))
    inbox.deliver(hurry.id, "sw-eng-1")
    exits.settle(inbox, "sw-eng-1", seat, "handed off its seat")
    for item in (hurry, handoff):
        assert (inbox.get(item.id).address, inbox.get(item.id).state) == ("sw-eng-1", "done")
        assert "quota notice ended" in inbox.get(item.id).reason
    store.seats.occupy("eng-1@sw", "sw-eng-2", 2)
    assert inbox.pending_mail("sw-eng-2") == []


@pytest.mark.feature("hive-drain-order-one-life")
@pytest.mark.parametrize("seat", ["", "eng-1@sw"])
def test_a_hive_hand_off_order_ends_with_the_life_it_was_sent_to(redis: Any, seat: str) -> None:
    from scripts.hive import handoff_order

    inbox, store = InboxStore(redis), RedisStore(redis)
    store.seats.occupy("eng-1@sw", "sw-eng-1", 1)
    drain = inbox.send(handoff_order.SENDER, "sw-eng-1", handoff_order.ORDER.format(hive="hive-three", slug="sw"))
    roll = inbox.send(handoff_order.SENDER, "sw-eng-1", handoff_order.ROLL.format(hive="hive-three", slug="sw"))
    taken = inbox.send(handoff_order.SENDER, "eng-1@sw", handoff_order.ROLL.format(hive="hive-three", slug="sw"))
    inbox.deliver(roll.id, "sw-eng-1")
    inbox.deliver(taken.id, "sw-eng-1")
    exits.settle(inbox, "sw-eng-1", seat, "handed off its seat")
    for item in (drain, roll, taken):
        after = inbox.get(item.id)
        assert (after.state, after.reason) == (
            "done",
            "done: sw-eng-1 handed off its seat; its hive hand off order ended with it",
        )
    store.seats.occupy("eng-1@sw", "sw-eng-2", 2)
    assert inbox.pending_mail("sw-eng-2") == []


@pytest.mark.feature("hive-drain-order-one-life")
def test_an_operator_message_that_is_no_hive_order_still_moves_to_the_seat_on_exit(redis: Any) -> None:
    from scripts.hive import handoff_order

    inbox, store = InboxStore(redis), RedisStore(redis)
    store.seats.occupy("eng-1@sw", "sw-eng-1", 1)
    roll = handoff_order.ROLL.format(hive="hive-three", slug="sw")
    sent = [
        inbox.send(handoff_order.SENDER, "sw-eng-1", "Rebase onto dev before you push."),
        inbox.send(handoff_order.SENDER, "sw-eng-1", roll + " Rebase onto dev first."),
        inbox.send("swarm", "sw-eng-1", roll),
    ]
    exits.settle(inbox, "sw-eng-1", "eng-1@sw", "handed off its seat")
    for item in sent:
        after = inbox.get(item.id)
        assert (after.address, after.state) == ("eng-1@sw", "pending")
    store.seats.occupy("eng-1@sw", "sw-eng-2", 2)
    assert sorted(item.id for item in inbox.pending_mail("sw-eng-2")) == sorted(item.id for item in sent)


@pytest.mark.parametrize("seat", ["", "eng-1@sw"])
def test_an_early_quota_warning_ends_with_the_life_it_warned(redis, seat):
    from scripts.swarm import capacity, quota_handoff

    inbox, store = InboxStore(redis), RedisStore(redis)
    store.seats.occupy("eng-1@sw", "sw-eng-1", 1)
    account = capacity.Account("claude", "work", "OPEN", 1, 50, 10, 3)
    warning = inbox.send("swarm", "sw-eng-1", quota_handoff.directive("sw", account, ["week"]))
    exits.settle(inbox, "sw-eng-1", seat, "handed off its seat")
    after = inbox.get(warning.id)
    assert (after.address, after.state) == ("sw-eng-1", "done")
    assert "quota notice ended" in after.reason
    store.seats.occupy("eng-1@sw", "sw-eng-2", 2)
    assert inbox.pending_mail("sw-eng-2") == []


@pytest.mark.parametrize(
    ("outcome", "state", "reason"),
    [
        ("", "cancelled", "cancelled: sw-eng-1 finished its task and exited before closing it"),
        ("eng-1@sw", "pending", "sw-eng-1 finished its task and exited; back to eng-1@sw for its next occupant"),
    ],
    ids=["finished", "handed off"],
)
def test_the_sweep_settles_seat_mail_a_settled_life_was_left_holding(redis, outcome, state, reason):
    inbox, store = InboxStore(redis), RedisStore(redis)
    item = seat_notice_taken(inbox, store, "delivered")
    store.seats.record_exit("sw-eng-1", outcome, "finished its task and exited")
    store.seats.occupy("eng-1@sw", "sw-eng-2", 2)
    assert inbox.open_items("sw-eng-1") == []
    exits.sweep(inbox, "sw", store, dict)
    after = inbox.get(item.id)
    assert (after.address, after.state, after.reason) == ("eng-1@sw", state, reason)
    assert inbox.history(item.id)[-1]["by"] == "swarm"


def test_the_sweep_leaves_seat_mail_its_live_taker_holds(redis):
    from scripts.swarm.store import AgentRecord

    inbox, store = InboxStore(redis), RedisStore(redis)
    item = seat_notice_taken(inbox, store, "delivered")
    store.seats.record_exit("sw-eng-1", "", "finished its task and exited")
    store.put_agent("sw", AgentRecord(name="sw-eng-1", lane="eng", task="t1", seat="eng-1@sw"))
    exits.sweep(inbox, "sw", store, dict)
    assert inbox.get(item.id).state == "delivered"


def test_a_quota_notice_on_the_seat_ends_with_the_life_that_took_it(redis):
    from scripts.swarm.quota_notice import HURRY

    inbox, store = InboxStore(redis), RedisStore(redis)
    store.seats.occupy("eng-1@sw", "sw-eng-1", 1)
    item = inbox.send("swarm", "eng-1@sw", HURRY)
    inbox.deliver(item.id, "sw-eng-1")
    exits.settle(inbox, "sw-eng-1", "eng-1@sw", "handed off its seat")
    after = inbox.get(item.id)
    assert (after.state, after.reason) == ("done", "done: sw-eng-1 handed off its seat; its quota notice ended with it")
    assert inbox.history(item.id)[-1]["by"] == "swarm"


def test_the_sender_of_seat_mail_a_finished_agent_took_is_told(redis):
    inbox, store = InboxStore(redis), RedisStore(redis)
    store.seats.occupy("eng-1@sw", "sw-eng-1", 1)
    item = inbox.send("sw-eng-3", "eng-1@sw", "Review this change.")
    inbox.deliver(item.id, "sw-eng-1")
    exits.settle(inbox, "sw-eng-1", "", "finished its task and exited")
    [notice] = inbox.pending_items("sw-eng-3")
    told = exits._told(item, "sw-eng-1", "finished its task and exited")
    assert (notice.sender, notice.text, notice.fyi) == ("swarm", told, True)


@pytest.mark.parametrize("seat", ["", "eng-1@sw"], ids=["finished", "handed off"])
@pytest.mark.parametrize("race", ["moved", "taken up"])
def test_seat_mail_that_changed_hands_during_settlement_is_left_alone(redis, monkeypatch, seat, race):
    inbox, store = InboxStore(redis), RedisStore(redis)
    item = seat_notice_taken(inbox, store, "delivered")
    redirect, move = inbox.redirect, "redirect" if seat else "withdraw"
    original = getattr(inbox, move)

    def change_hands_first(*args, **kwargs):
        if race == "moved":
            redirect(item.id, "swarm", "eng-9@sw", "moved meanwhile")
        else:
            store.seats.occupy("eng-1@sw", "sw-eng-2", 2)
            inbox.read(item.id, "sw-eng-2")
        return original(*args, **kwargs)

    monkeypatch.setattr(inbox, move, change_hands_first)
    exits.settle(inbox, "sw-eng-1", seat, "exited")
    after = inbox.get(item.id)
    expected = ("eng-9@sw", "pending") if race == "moved" else ("eng-1@sw", "read")
    assert (after.address, after.state) == expected


def seat_mail(inbox, store, seat, sender="sender", text="contract\nsecond line"):
    from scripts.swarm.naming import TYPES, NameRegistry

    names = NameRegistry(inbox.redis)
    names.mint_code("sw", "sw", "/repo")
    lane = seat.partition("-")[0]
    occupant = names.next("sw", lane if lane in TYPES else "eng")
    store.seats.occupy(seat, occupant, 1)
    return inbox.send(sender, seat, text), occupant


@pytest.mark.parametrize(("lane", "cap"), [("eng", 2), ("ci", 1), ("plan", 0)])
@pytest.mark.parametrize("state", ["pending", "delivered", "confirmed", "read"])
def test_seat_mail_above_its_lane_cap_is_settled_and_its_sender_told(redis, lane, cap, state):
    inbox, store = InboxStore(redis), RedisStore(redis)
    store.create(SwarmConfig("sw", "/repo", 2, 1, max_plan=0))
    item, occupant = seat_mail(inbox, store, f"{lane}-3@sw")
    if state in ("delivered", "confirmed"):
        inbox.deliver(item.id, occupant)
    if state == "confirmed":
        inbox.confirm(item.id, occupant)
    if state == "read":
        inbox.read(item.id, occupant)
    exits.sweep(inbox, "sw", store, dict)
    closed = inbox.get(item.id)
    assert (closed.address, closed.state) == (f"{lane}-3@sw", "cancelled")
    assert closed.reason == f"cancelled: {lane}-3@sw can get no successor: the {lane} lane cap is {cap}"
    assert inbox.history(item.id)[-1]["by"] == "swarm"
    [notice] = inbox.pending_items("sender")
    assert notice.fyi is True
    assert notice.sender == "swarm"
    assert notice.text == (
        f"{lane}-3@sw can get no successor: the {lane} lane cap is {cap}, so your message {item.id}: contract "
        "is closed. Send it to whoever carries that work on if it still matters."
    )


@pytest.mark.parametrize("seat", ["eng-2@sw", "ci-1@sw", "plan-3@sw", "qa-9@sw", "eng-x@sw"])
def test_seat_mail_within_its_lane_cap_waits_for_the_next_occupant(redis, seat):
    inbox, store = InboxStore(redis), RedisStore(redis)
    store.create(SwarmConfig("sw", "/repo", 2, 1, max_plan=3))
    item, _ = seat_mail(inbox, store, seat)
    exits.sweep(inbox, "sw", store, dict)
    assert (inbox.get(item.id).address, inbox.get(item.id).state) == (seat, "pending")
    assert inbox.pending_items("sender") == []


@pytest.mark.feature("swarm-review-seat-mail")
def test_review_seat_mail_above_the_review_lane_cap_is_settled_and_within_it_waits(redis: Any) -> None:
    inbox, store = InboxStore(redis), RedisStore(redis)
    store.create(SwarmConfig("sw", "/repo", 2, 1, max_review=1))
    kept, _ = seat_mail(inbox, store, "review-1@sw")
    item, _ = seat_mail(inbox, store, "review-2@sw")
    exits.sweep(inbox, "sw", store, dict)
    after = inbox.get(item.id)
    assert (inbox.get(kept.id).address, inbox.get(kept.id).state) == ("review-1@sw", "pending")
    assert (after.address, after.state) == ("review-2@sw", "cancelled")
    assert after.reason == "cancelled: review-2@sw can get no successor: the review lane cap is 1"
    assert [notice.text for notice in inbox.pending_items("sender")] == [
        f"review-2@sw can get no successor: the review lane cap is 1, so your message {item.id}: contract "
        "is closed. Send it to whoever carries that work on if it still matters."
    ]


def test_a_live_agent_above_the_cap_keeps_its_seat_mail(redis):
    from scripts.swarm.store import AgentRecord

    inbox, store = InboxStore(redis), RedisStore(redis)
    store.create(SwarmConfig("sw", "/repo", 0, 0, state="stopped"))
    item, occupant = seat_mail(inbox, store, "eng-3@sw")
    store.put_agent("sw", AgentRecord(name=occupant, lane="eng", task="t3", seat="eng-3@sw"))
    exits.sweep(inbox, "sw", store, dict)
    assert inbox.get(item.id).state == "pending"


def test_a_finished_agent_above_the_cap_leaves_its_seat_mail_to_be_settled(redis):
    from scripts.swarm.store import AgentRecord

    inbox, store = InboxStore(redis), RedisStore(redis)
    store.create(SwarmConfig("sw", "/repo", 0, 0))
    item, occupant = seat_mail(inbox, store, "eng-1@sw")
    store.put_agent("sw", AgentRecord(name=occupant, lane="eng", task="t1", seat="eng-1@sw", state="finished"))
    exits.sweep(inbox, "sw", store, dict)
    assert inbox.get(item.id).reason == "cancelled: eng-1@sw can get no successor: the eng lane cap is 0"


def test_a_stopping_swarm_keeps_mail_on_seats_within_its_cap(redis):
    inbox, store = InboxStore(redis), RedisStore(redis)
    store.create(SwarmConfig("sw", "/repo", 1, 0, state="stopping"))
    item, _ = seat_mail(inbox, store, "eng-1@sw")
    exits.sweep(inbox, "sw", store, dict)
    assert inbox.get(item.id).state == "pending"


def test_a_stopped_swarm_settles_the_mail_on_its_lane_seats_but_not_its_master(redis):
    inbox, store = InboxStore(redis), RedisStore(redis)
    store.create(SwarmConfig("sw", "/repo", 3, 3, state="stopped"))
    item, _ = seat_mail(inbox, store, "ci-1@sw", text="x" * 250)
    master, _ = seat_mail(inbox, store, "master@sw")
    exits.sweep(inbox, "sw", store, dict)
    assert inbox.get(item.id).reason == "cancelled: ci-1@sw can get no successor: the swarm stopped"
    assert inbox.get(master.id).state == "pending"
    [notice] = inbox.pending_items("sender")
    assert notice.text.startswith(f"ci-1@sw can get no successor: the swarm stopped, so your message {item.id}: ")
    assert notice.text.count("x") == 200


def test_seat_mail_moved_elsewhere_during_settlement_is_left_alone(redis, monkeypatch):
    inbox, store = InboxStore(redis), RedisStore(redis)
    store.create(SwarmConfig("sw", "/repo", 0, 0))
    item, _ = seat_mail(inbox, store, "eng-3@sw")
    later = inbox.send("other", "eng-3@sw", "later contract")
    snapshot = inbox.open_items("eng-3@sw")
    inbox.redirect(item.id, "swarm", "eng-1@sw", "moved meanwhile")
    held = {"eng-3@sw": snapshot}
    monkeypatch.setattr(inbox, "open_items_of", lambda addresses: {at: held.get(at, []) for at in addresses})
    exits.sweep(inbox, "sw", store, dict)
    assert (inbox.get(item.id).address, inbox.get(item.id).state) == ("eng-1@sw", "pending")
    assert inbox.pending_items("sender") == []
    assert inbox.get(later.id).state == "cancelled"


def test_a_seat_within_its_cap_does_not_stop_the_settling_of_a_later_seat(redis):
    inbox, store = InboxStore(redis), RedisStore(redis)
    store.create(SwarmConfig("sw", "/repo", 1, 0))
    kept, _ = seat_mail(inbox, store, "eng-1@sw")
    settled, _ = seat_mail(inbox, store, "eng-3@sw")
    exits.sweep(inbox, "sw", store, dict)
    assert (inbox.get(kept.id).state, inbox.get(settled.id).state) == ("pending", "cancelled")


def test_swarm_mail_on_a_seat_above_its_cap_is_settled_without_a_notice(redis):
    inbox, store = InboxStore(redis), RedisStore(redis)
    store.create(SwarmConfig("sw", "/repo", 0, 0))
    item, _ = seat_mail(inbox, store, "eng-1@sw", sender="swarm")
    exits.sweep(inbox, "sw", store, dict)
    assert inbox.get(item.id).state == "cancelled"
    assert [entry.id for entry in inbox.inbox("swarm")] == []
    assert [entry.id for entry in inbox.inbox("master@sw")] == []


def test_settling_unfillable_seat_mail_withdraws_its_open_master_escalation(redis):
    inbox, store = InboxStore(redis), RedisStore(redis)
    store.create(SwarmConfig("sw", "/repo", 0, 0))
    item, _ = seat_mail(inbox, store, "eng-1@sw")
    answered = inbox.send("swarm", "master@sw", "earlier escalation", ref=f"inbox-escalation:{item.id}")
    inbox.close(answered.id, "swarm", "done", "answered")
    raised = inbox.send("swarm", "master@sw", "nobody read it", ref=f"inbox-escalation:{item.id}")
    inbox.note(item.id, "woken", "swarm", "prompted sw-eng-1 to read its inbox", 2)
    inbox.note(item.id, wake.TO_MASTER, "swarm", wake.raised_note("master@sw", answered.id), 3)
    inbox.note(item.id, wake.TO_MASTER, "swarm", wake.raised_note("master@sw", raised.id), 4)
    exits.sweep(inbox, "sw", store, dict)
    withdrawn = inbox.get(raised.id)
    assert withdrawn.state == "cancelled"
    assert withdrawn.reason == f"cancelled: message {item.id} is closed, eng-1@sw can get no successor"
    assert inbox.history(raised.id)[-1]["by"] == "swarm"
    assert inbox.get(answered.id).state == "done"


def test_the_sweep_settles_seat_mail_of_an_unknown_swarm_as_before(redis):
    inbox, store = InboxStore(redis), RedisStore(redis)
    item, _ = seat_mail(inbox, store, "eng-3@sw")
    exits.sweep(inbox, "sw", store, dict)
    assert inbox.get(item.id).state == "pending"


def test_a_later_sweep_runs_no_quiet_check_or_exit_read_for_an_agent_found_settled(
    redis: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, inbox = RedisStore(redis), InboxStore(redis)
    store.create(SwarmConfig("sw", "/repo", 0, 0))
    for n in (1, 2, 3):
        store.seats.occupy(f"eng-{n}@sw", f"sw-eng-{n}", n)
    exits.sweep(inbox, "sw", store, dict)
    exits.sweep(inbox, "sw", store, dict)
    reads, quiet = [], inbox.quiet
    exited, read_exits = [], store.seats.exits
    monkeypatch.setattr(inbox, "quiet", lambda names: reads.append(sorted(names)) or quiet(names))
    monkeypatch.setattr(store.seats, "exits", lambda names: exited.append(sorted(names)) or read_exits(names))
    exits.sweep(inbox, "sw", store, dict)
    assert inbox.redis.smembers(inbox.key(SETTLED_EXITS)) == {"sw-eng-1", "sw-eng-2", "sw-eng-3"}
    assert exited == [[]]
    assert reads == [["eng-1@sw", "eng-2@sw", "eng-3@sw"]]


def test_an_agent_the_sweep_had_to_settle_stays_unmarked_until_a_sweep_finds_it_quiet(redis: Any) -> None:
    store, inbox = RedisStore(redis), InboxStore(redis)
    store.create(SwarmConfig("sw", "/repo", 1, 0))
    store.seats.occupy("eng-1@sw", "sw-eng-1", 1)
    exits.sweep(inbox, "sw", store, dict)
    assert inbox.redis.smembers(inbox.key(SETTLED_EXITS)) == set()
    exits.sweep(inbox, "sw", store, dict)
    assert inbox.redis.smembers(inbox.key(SETTLED_EXITS)) == {"sw-eng-1"}


def test_marking_keeps_only_the_quiet_names_settled(redis: Any) -> None:
    inbox = InboxStore(redis)
    inbox.send("sender", "sw-eng-2", "open")
    inbox.mark_exits_settled(["sw-eng-1", "sw-eng-2"])
    assert inbox.redis.smembers(inbox.key(SETTLED_EXITS)) == {"sw-eng-1"}


def test_marking_drops_a_name_mail_reached_before_its_recheck(redis: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    inbox = InboxStore(redis)
    monkeypatch.setattr(inbox, "quiet", lambda names: set())
    inbox.mark_exits_settled(["sw-eng-1", "sw-eng-2"])
    assert inbox.redis.smembers(inbox.key(SETTLED_EXITS)) == set()


def test_marking_no_names_reads_nothing(redis: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    inbox, reads = InboxStore(redis), []
    monkeypatch.setattr(inbox, "quiet", lambda names: reads.append(names) or set())
    inbox.mark_exits_settled([])
    assert (reads, inbox.redis.smembers(inbox.key(SETTLED_EXITS))) == ([], set())


def test_mail_sent_to_a_settled_agent_clears_its_mark(redis: Any) -> None:
    inbox = InboxStore(redis)
    inbox.redis.sadd(inbox.key(SETTLED_EXITS), "sw-eng-1", "sw-eng-2")
    inbox.send("sender", "sw-eng-1", "late")
    assert inbox.redis.smembers(inbox.key(SETTLED_EXITS)) == {"sw-eng-2"}


def test_mail_redirected_to_a_settled_agent_clears_its_mark(redis: Any) -> None:
    inbox = InboxStore(redis)
    item = inbox.send("sender", "sw-eng-2", "contract")
    inbox.redis.sadd(inbox.key(SETTLED_EXITS), "sw-eng-1", "sw-eng-3")
    inbox.redirect(item.id, "swarm", "sw-eng-1", "moved")
    assert inbox.redis.smembers(inbox.key(SETTLED_EXITS)) == {"sw-eng-3"}


def test_mail_reopened_at_a_settled_agent_clears_its_mark(redis: Any) -> None:
    inbox = InboxStore(redis)
    item = inbox.send("sender", "sw-eng-1", "question")
    answer = inbox.reply(item.id, "sw-eng-1", "answer")
    inbox.redis.sadd(inbox.key(SETTLED_EXITS), "sw-eng-1", "sw-eng-3")
    inbox.reopen(answer, "swarm", "reopened")
    assert inbox.redis.smembers(inbox.key(SETTLED_EXITS)) == {"sw-eng-3"}


SLAVE_SEAT = "slave@sw"


def slave_seated(store: RedisStore, seat: str = SLAVE_SEAT, hive: str = "") -> AgentRecord:
    name: str = store.next_name("sw", "slave")
    record = AgentRecord(name, "slave", seat.partition("@")[0], seat=seat, state="working", hive=hive)
    store.put_agent("sw", record)
    store.seats.occupy(seat, name, 1)
    return record


def slave_leaves(store: RedisStore, inbox: InboxStore, slave: AgentRecord, way: str = "settle") -> None:
    """The slave ends the way a tick drops it, the way a tick retires a finished one, or by its own exit command."""
    from scripts.tick.steps import agents, common

    if way == "drop":
        common._drop("sw", store, FakeLedger([]), {}, slave)
    elif way == "retire":
        ended = replace(slave, state="finished")
        store.put_agent("sw", ended)
        retired = agents._retire_ended("sw", store, FakeLedger([]), FakeRuntime(), {}, ended, 10)
        assert retired == [f"retired {slave.name}"]
    else:
        store.drop_agent("sw", slave.name)
        exits.settle(inbox, slave.name, "", "stopped")


@pytest.mark.feature("slave-seat-mail-kept")
@pytest.mark.parametrize("way", ["settle", "drop", "retire"])
def test_seat_mail_a_stopped_slave_took_waits_for_the_next_slave(redis: Any, way: str) -> None:
    inbox, store = InboxStore(redis), RedisStore(redis)
    store.create(SwarmConfig("sw", "/repo", 1, 0))
    slave = slave_seated(store)
    first, second = (inbox.send("sender", SLAVE_SEAT, text) for text in ("close my task", "read the live figures"))
    inbox.deliver(first.id, slave.name)
    inbox.deliver(second.id, slave.name)
    inbox.confirm(second.id, slave.name)
    slave_leaves(store, inbox, slave, way)
    exits.sweep(inbox, "sw", store, dict)
    following = slave_seated(store)
    assert following.name != slave.name
    assert [(mail.id, mail.address) for mail in inbox.pending_mail(following.name)] == [
        (first.id, SLAVE_SEAT),
        (second.id, SLAVE_SEAT),
    ]
    assert inbox.pending_items("sender") == []


@pytest.mark.feature("slave-seat-mail-kept")
def test_mail_sent_to_a_stopped_slaves_own_name_moves_to_its_seat(redis: Any) -> None:
    inbox, store = InboxStore(redis), RedisStore(redis)
    store.create(SwarmConfig("sw", "/repo", 1, 0))
    slave = slave_seated(store)
    item = inbox.send("sender", slave.name, "close my task")
    assert item.address == slave.name
    slave_leaves(store, inbox, slave)
    assert [mail.id for mail in inbox.pending_mail(slave_seated(store).name)] == [item.id]
    assert inbox.pending_items("sender") == []


@pytest.mark.feature("slave-seat-mail-kept")
def test_seat_mail_stamped_with_the_masters_task_stays_with_the_next_slave(redis: Any) -> None:
    inbox, store, slave = second_slave(redis)
    item = inbox.send("sender", slave.seat, "close my task", task="master-2")
    inbox.deliver(item.id, slave.name)
    slave_leaves(store, inbox, slave)
    following = slave_seated(store, slave.seat)
    exits.sweep(inbox, "sw", store, dict)
    assert [mail.id for mail in inbox.pending_mail(following.name)] == [item.id]
    assert inbox.pending_items("sender") == []


@pytest.mark.feature("slave-seat-mail-kept")
def test_a_quota_notice_a_slave_took_from_its_seat_ends_with_that_slave(redis: Any) -> None:
    from scripts.swarm.quota_notice import HURRY

    inbox, store = InboxStore(redis), RedisStore(redis)
    store.create(SwarmConfig("sw", "/repo", 1, 0))
    slave = slave_seated(store)
    item = inbox.send("swarm", SLAVE_SEAT, HURRY)
    inbox.deliver(item.id, slave.name)
    slave_leaves(store, inbox, slave)
    assert (inbox.get(item.id).state, inbox.pending_mail(slave_seated(store).name)) == ("done", [])


def close_slave_seat(store: RedisStore, how: str, master: str = "master-2@sw") -> str:
    """Close the slave seat of a master seat for good and return why it gets no next slave."""
    from scripts.swarm.store import PREFIX
    from scripts.swarm_v2.masters import MasterSeats

    seats = MasterSeats(store.redis)
    if how == "retired":
        seats.retire("sw", master, 1)
    elif how == "count":
        seats.set_count("sw", 1)
    elif how == "gone":
        store.redis.srem(f"{PREFIX}:index", "sw")
        return "the swarm is gone"
    else:
        store.update("sw", state=how)
        return f"the swarm is {how}"
    return f"its master seat {master} is retired or no longer counted"


def second_slave(redis: Any) -> tuple[InboxStore, RedisStore, AgentRecord]:
    from scripts.swarm_v2.masters import MasterSeats

    store = RedisStore(redis)
    store.create(SwarmConfig("sw", "/repo", 1, 0))
    MasterSeats(redis).set_count("sw", 2)
    return InboxStore(redis), store, slave_seated(store, "slave-2@sw")


@pytest.mark.feature("slave-seat-mail-kept")
@pytest.mark.parametrize("how", ["retired", "count", "stopping", "stopped", "gone"])
def test_seat_mail_a_slave_took_is_withdrawn_when_its_seat_is_closed_for_good(redis: Any, how: str) -> None:
    inbox, store, slave = second_slave(redis)
    item = inbox.send("sender", slave.seat, "close my task")
    inbox.deliver(item.id, slave.name)
    close_slave_seat(store, how)
    slave_leaves(store, inbox, slave)
    closed = inbox.get(item.id)
    assert (closed.state, closed.reason) == ("cancelled", f"cancelled: {slave.name} stopped before closing it")
    [notice] = inbox.pending_items("sender")
    assert notice.text.startswith(f"{slave.name} stopped before closing your message {item.id}: close my task. ")


@pytest.mark.feature("slave-seat-mail-kept")
@pytest.mark.parametrize("how", ["retired", "count", "stopping", "stopped"])
def test_mail_waiting_at_a_slave_seat_is_withdrawn_once_the_seat_closes_for_good(redis: Any, how: str) -> None:
    inbox, store, slave = second_slave(redis)
    item = inbox.send("sender", slave.seat, "close my task")
    inbox.deliver(item.id, slave.name)
    slave_leaves(store, inbox, slave)
    exits.sweep(inbox, "sw", store, dict)
    assert (inbox.get(item.id).address, inbox.get(item.id).state) == ("slave-2@sw", "pending")
    why = close_slave_seat(store, how)
    exits.sweep(inbox, "sw", store, dict)
    assert inbox.get(item.id).reason == f"cancelled: slave-2@sw can get no successor: {why}"
    [notice] = inbox.pending_items("sender")
    assert notice.text.startswith(f"slave-2@sw can get no successor: {why}, so your message {item.id}: close my task ")


@pytest.mark.feature("slave-seat-mail-kept")
@pytest.mark.parametrize(("before", "after"), [("", "m1"), ("m1", ""), ("m1", "m1")])
def test_mail_waiting_at_a_slave_seat_follows_the_next_slave_to_its_hive(
    redis: Any, monkeypatch: pytest.MonkeyPatch, before: str, after: str
) -> None:
    from scripts.hive import auth, scope

    def started(hive: str, previous: str = "") -> AgentRecord:
        name: str = store.next_name("sw", "slave")
        record = AgentRecord(name, "slave", "slave", seat=SLAVE_SEAT, hive=hive)
        admitted = store.start_execution("sw", record, previous)
        store.seats.occupy(SLAVE_SEAT, name, 1)
        return admitted

    monkeypatch.setattr(scope, "member", lambda: "")
    inbox, store = InboxStore(redis), RedisStore(redis)
    store.create(SwarmConfig("sw", "/repo", 1, 0))
    redis.hset(f"{auth.PREFIX}:member:m1", mapping={"name": "m1", "ledger": "digest"})
    redis.sadd(auth.INDEX, "m1")
    slave = started(before)
    item = inbox.send("sender", SLAVE_SEAT, "close my task")
    InboxStore(redis, world=before).deliver(item.id, slave.name)
    slave_leaves(store, inbox, slave)
    following = started(after, slave.execution_id)
    exits.sweep(inbox, "sw", store, dict)
    assert [mail.id for mail in InboxStore(redis, world=after).pending_mail(following.name)] == [item.id]
    assert inbox.pending_items("sender") == []


@pytest.mark.feature("slave-seat-mail-kept")
def test_the_registered_check_fails_once_a_slave_stop_withdraws_its_seat_mail(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.feature_checks import slave_seat_mail
    from scripts.swarm import fresh_proof

    assert fresh_proof._observe("slave-seat-mail-kept") is True
    assert slave_seat_mail._settled("running") == (["slave@probe"], 0)
    assert slave_seat_mail._settled("stopped") == ([], 1)
    monkeypatch.setattr(exits, "_next_slave_seat", lambda inbox, name: "")
    assert fresh_proof._observe("slave-seat-mail-kept") is False


WORK = (
    ("engineer@323133-28063", ""),
    ("ci@323133-15991", ""),
    ("master@323133-1692", ""),
    ("operator", ""),
    ("swarm", "sw:event:tasks/t1:4"),
)


def pile_up(redis: Any, rounds: int) -> tuple[list[str], list[str]]:
    """The ids of the work mail and of the repeating notices one slave seat holds after some rounds."""
    from scripts.swarm import ledger_events, master_loop, seat_crons

    inbox, crons = InboxStore(redis), InboxStore(redis, scheduler_cron=True)
    work = [inbox.send(sender, SLAVE_SEAT, f"please answer {sender}", ref=ref).id for sender, ref in WORK]
    doc: dict[str, Any] = {"tasks": [], "_meta": {"rev": 1, "events": []}}
    for turn in range(rounds):
        crons.send(seat_crons.OWNER, SLAVE_SEAT, f"Resource check (seat cron) {turn}")
        inbox.send("tick@sw", SLAVE_SEAT, "the duties of the master loop", ref=master_loop.ref("sw", str(turn)))
        inbox.send("swarm", SLAVE_SEAT, "an agent finished its task", fyi=True)
        shown = [{"id": f"stall/{n}", "kind": "stale claim", "subject": "t1", "summary": ""} for n in range(turn + 1)]
        assert ledger_events.findings_pass(inbox, RedisStore(redis), "sw", shown, doc)
    notices = [item.id for item in inbox.open_items(SLAVE_SEAT) if item.id not in work]
    assert len(notices) == 4 * rounds
    return work, notices


@pytest.mark.feature("slave-mail-flood")
@pytest.mark.parametrize("way", ["settle", "drop", "retire"])
@pytest.mark.parametrize("taken", [False, True])
def test_the_next_slave_gets_the_mail_that_needs_an_answer_and_none_of_the_pile(
    redis: Any, way: str, taken: bool
) -> None:
    inbox, store = InboxStore(redis), RedisStore(redis)
    store.create(SwarmConfig("sw", "/repo", 1, 0))
    slave = slave_seated(store)
    work, notices = pile_up(redis, 5)
    if taken:
        for item in work + [notice for notice in notices if not inbox.get(notice).fyi]:
            inbox.deliver(item, slave.name)
    slave_leaves(store, inbox, slave, way)
    assert sorted(item.id for item in inbox.open_items(SLAVE_SEAT)) == sorted(work)
    following = slave_seated(store)
    exits.sweep(inbox, "sw", store, dict)
    assert sorted(item.id for item in inbox.pending_mail(following.name)) == sorted(work)
    assert {inbox.get(notice).state for notice in notices} == {"done"}


@pytest.mark.feature("slave-mail-flood")
@pytest.mark.parametrize("late", [False, True])
def test_the_sweep_ends_the_notices_of_a_gone_slave_and_leaves_those_of_the_live_one(
    redis: Any, monkeypatch: pytest.MonkeyPatch, late: bool
) -> None:
    from scripts.inbox import store as inbox_store

    inbox, store = InboxStore(redis), RedisStore(redis)
    crons = InboxStore(redis, scheduler_cron=True, keep_seat=True)
    store.create(SwarmConfig("sw", "/repo", 1, 0))
    gone = slave_seated(store)
    store.drop_agent("sw", gone.name)
    if late:
        exits.settle(inbox, gone.name, "", "stopped")
        exits.sweep(inbox, "sw", store, dict)
    monkeypatch.setattr(inbox_store, "now_ms", lambda: 5)
    old = crons.send("seat crons", SLAVE_SEAT, "email due check")
    live = store.next_name("sw", "slave")
    store.put_agent("sw", AgentRecord(live, "slave", "slave", seat=SLAVE_SEAT, state="working"))
    store.seats.occupy(SLAVE_SEAT, live, 10)
    monkeypatch.setattr(inbox_store, "now_ms", lambda: 20)
    fresh = crons.send("seat crons", SLAVE_SEAT, "email due check")
    exits.sweep(inbox, "sw", store, dict)
    assert (inbox.get(old.id).state, inbox.get(fresh.id).state) == ("done", "pending")
    assert [item.id for item in inbox.pending_mail(live)] == [fresh.id]


def told_on(inbox: InboxStore) -> list[str]:
    """The ids of the messages whose sender was told that they are closed, one entry for each time it was told."""
    prefix = inbox.key("item", "")
    texts = [inbox.get(key[len(prefix) :]).text for key in inbox.redis.scan_iter(match=prefix + "*")]
    return sorted(text.split("your message ", 1)[1].split(":", 1)[0] for text in texts if "your message " in text)


@pytest.mark.feature("slave-mail-flood")
@pytest.mark.parametrize("how", ["retired", "stopping", "stopped"])
@pytest.mark.parametrize("way", ["settle", "lost"])
@pytest.mark.parametrize("taken", [False, True])
def test_a_slave_seat_closed_for_good_ends_its_notices_and_answers_its_work_mail_once(
    redis: Any, how: str, way: str, taken: bool
) -> None:
    inbox, store = InboxStore(redis), RedisStore(redis)
    store.create(SwarmConfig("sw", "/repo", 1, 0))
    slave = slave_seated(store)
    work, notices = pile_up(redis, 5)
    if taken:
        for item in work + [notice for notice in notices if not inbox.get(notice).fyi]:
            inbox.deliver(item, slave.name)
    close_slave_seat(store, how, "master@sw")
    if way == "lost":
        store.drop_agent("sw", slave.name)
    else:
        slave_leaves(store, inbox, slave, way)
    exits.sweep(inbox, "sw", store, dict)
    exits.sweep(inbox, "sw", store, dict)
    assert {inbox.get(notice).state for notice in notices} == {"done"}
    assert {inbox.get(item).state for item in work} == {"cancelled"}
    assert told_on(inbox) == sorted(item for item in work if inbox.get(item).sender != "swarm")


@pytest.mark.feature("slave-mail-flood")
@pytest.mark.parametrize("how", ["retired", "stopping", "stopped"])
def test_a_notice_left_at_an_empty_slave_seat_ends_with_the_seat(redis: Any, how: str) -> None:
    inbox, store = InboxStore(redis, keep_seat=True), RedisStore(redis)
    store.create(SwarmConfig("sw", "/repo", 1, 0))
    slave_leaves(store, inbox, slave_seated(store))
    exits.sweep(inbox, "sw", store, dict)
    crons = InboxStore(redis, scheduler_cron=True, keep_seat=True)
    notice = crons.send("seat crons", SLAVE_SEAT, "email due check")
    work = inbox.send("engineer@323133-28063", SLAVE_SEAT, "please answer")
    close_slave_seat(store, how, "master@sw")
    exits.sweep(inbox, "sw", store, dict)
    assert (inbox.get(notice.id).state, inbox.get(work.id).state) == ("done", "cancelled")
    assert told_on(inbox) == [work.id]


@pytest.mark.feature("slave-mail-flood")
def test_a_cron_item_at_a_lane_seat_still_waits_for_its_next_occupant(redis: Any) -> None:
    inbox, store = InboxStore(redis), RedisStore(redis)
    store.create(SwarmConfig("sw", "/repo", 1, 0))
    store.seats.occupy("eng-1@sw", "sw-eng-1", 1)
    item = InboxStore(redis, scheduler_cron=True).send("sender", "eng-1@sw", "check the run")
    inbox.deliver(item.id, "sw-eng-1")
    exits.settle(inbox, "sw-eng-1", "eng-1@sw", "handed off")
    assert (inbox.get(item.id).state, inbox.get(item.id).address) == ("pending", "eng-1@sw")


@pytest.mark.feature("slave-mail-flood")
def test_the_registered_check_fails_once_a_slave_stop_keeps_its_cron_notice(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm import fresh_proof

    assert fresh_proof._observe("slave-mail-flood") is True
    monkeypatch.setattr(exits, "_repeats", lambda item: False)
    assert fresh_proof._observe("slave-mail-flood") is False
