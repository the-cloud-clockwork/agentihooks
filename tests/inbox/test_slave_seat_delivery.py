from typing import Any

import pytest

from hooks.context import inbox_delivery
from scripts.inbox import wake
from scripts.inbox.pool import MasterPool
from scripts.inbox.store import InboxStore, Item
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from tests.inbox.test_wake import FakeHerdr, FakeLedger

pytestmark = [pytest.mark.unit, pytest.mark.feature("slave-seat-delivery")]

SLUG = "sw"
FRONT = "master@sw"
SECOND = "master-2@sw"
SLAVE = "slave@sw"


@pytest.fixture
def swarm() -> RedisStore:
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    store.create(SwarmConfig(SLUG, "/repo", max_eng=1, max_ci=1))
    for seat, name, lane in (
        (FRONT, "sw-master-1", "master"),
        (SECOND, "sw-master-2", "master"),
        (SLAVE, "sw-slave-1", "slave"),
        ("slave-2@sw", "sw-slave-2", "slave"),
    ):
        store.put_agent(SLUG, AgentRecord(name, lane, lane, seat=seat, state="working"))
        store.seats.occupy(seat, name, at=1)
    return store


@pytest.mark.parametrize("cron", [False, True])
@pytest.mark.feature("slave-seat-delivery")
def test_rerouted_master_mail_is_claimed_by_the_live_slave(
    swarm: RedisStore, monkeypatch: pytest.MonkeyPatch, cron: bool
) -> None:
    inbox = InboxStore(swarm.redis, session_id="slave-session", scheduler_cron=cron)
    sender = "master@sw" if cron else "eng@abcdef-0001"
    item = inbox.send(sender, FRONT, "delivery canary")
    assert item.address == SLAVE
    assert inbox.redis.zscore(inbox.pool.key(""), item.id) is None
    assert [row.id for row in inbox.pending_mail("sw-slave-1")] == [item.id]
    monkeypatch.setattr(inbox_delivery, "connect", lambda env: inbox)
    rendered = inbox_delivery.pending_context("slave-session", {"AGENTIHOOKS_AGENT_NAME": "sw-slave-1"})
    assert "delivery canary" in rendered
    assert inbox.get(item.id).state == "delivered"
    assert inbox.get(item.id).sender == sender
    assert inbox.history(item.id)[-1]["by"] == "sw-slave-1"


@pytest.mark.feature("inbox-close-outcomes")
def test_slave_handoff_returns_the_original_item_to_the_masters_inbox(
    swarm: RedisStore, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.inbox import cli

    inbox = InboxStore(swarm.redis, session_id="slave-session")
    monkeypatch.setattr(cli, "connect", lambda: inbox)
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", "sw-slave-1")
    item = inbox.send("eng@abcdef-0001", FRONT, "worker report")
    assert item.address == SLAVE
    delivered = inbox.deliver(item.id, "sw-slave-1")
    assert delivered is not None and delivered.state == "delivered"
    confirmed = inbox.confirm(item.id, "sw-slave-1")
    assert confirmed is not None and confirmed.state == "confirmed"
    assert cli.main(["close", item.id, "handoff", FRONT]) == 0
    capsys.readouterr()
    moved = inbox.get(item.id)
    assert (moved.address, moved.state, moved.reason) == (FRONT, "pending", f"handed off to {FRONT}")
    assert (moved.sender, moved.text) == (item.sender, item.text)
    assert [row.id for row in inbox.pending_mail("sw-master-1")] == [item.id]
    assert inbox.open_mail("sw-slave-1") == []
    assert [entry["state"] for entry in inbox.history(item.id)] == ["pending", "delivered", "confirmed", "pending"]
    assert inbox.history(item.id)[-1]["by"] == "sw-slave-1"
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", "sw-master-1")
    assert cli.main(["inbox", "--of", FRONT]) == 0
    assert capsys.readouterr().out == f"{item.id}\tpending\t{item.sender}\tworker report\n"
    received = inbox.deliver(item.id, "sw-master-1")
    assert received is not None and received.state == "delivered"
    closed = inbox.close(item.id, "sw-master-1", "done", "reviewed")
    assert closed is not None and closed.state == "done"


@pytest.mark.feature("inbox-close-outcomes")
@pytest.mark.parametrize("state", ["empty", "unregistered", "finished", "ended", "departed", "moved"])
def test_handoff_to_a_seat_without_a_live_occupant_still_closes(swarm: RedisStore, state: str) -> None:
    inbox = InboxStore(swarm.redis)
    target = "eng-9@sw"
    if state != "empty":
        swarm.seats.occupy(target, "sw-eng-9", at=2)
    if state not in ("empty", "unregistered"):
        seat = "eng-8@sw" if state == "moved" else target
        status = "working" if state in ("departed", "moved") else state
        swarm.put_agent(SLUG, AgentRecord("sw-eng-9", "eng", "eng", seat=seat, state=status))
    if state == "departed":
        swarm.seats.record_exit("sw-eng-9", target, "stopped")
    item = inbox.send("operator", SLAVE, "worker report")
    moved = inbox.close(item.id, "sw-slave-1", "handoff", target)
    assert moved is not None
    assert (moved.address, moved.state, moved.reason) == (SLAVE, "handed_off", f"handed off to {target}")
    assert inbox.pending_mail(target) == []


@pytest.mark.feature("inbox-close-outcomes")
@pytest.mark.parametrize("state", ["starting", "retiring", "retired", "requested"])
def test_handoff_does_not_deliver_to_an_unavailable_master(swarm: RedisStore, state: str) -> None:
    from scripts.swarm_v2.masters import MasterSeats

    if state == "retired":
        MasterSeats(swarm.redis).retire(SLUG, SECOND, 1)
    elif state == "requested":
        swarm.redis.hset(swarm.key(SLUG, "master-retire-requests"), "sw-master-2", '{"reason":"scale down"}')
    else:
        swarm.put_agent(SLUG, AgentRecord("sw-master-2", "master", "master", seat=SECOND, state=state))
    inbox = InboxStore(swarm.redis)
    item = inbox.send("operator", SLAVE, "worker report")
    moved = inbox.close(item.id, "sw-slave-1", "handoff", SECOND)
    assert moved is not None and (moved.address, moved.state) == (SLAVE, "handed_off")
    assert inbox.pending_mail(SECOND) == []


@pytest.mark.feature("inbox-close-outcomes")
def test_handoff_binds_the_new_receivers_task(swarm: RedisStore) -> None:
    from scripts.inbox.exits import _settle_peer_mail

    target = "eng-1@sw"
    receiver = AgentRecord("sw-eng-1", "eng", "t2", seat=target, state="working")
    swarm.put_agent(SLUG, receiver)
    swarm.seats.occupy(target, "sw-eng-1", at=2)
    inbox = InboxStore(swarm.redis)
    item = inbox.send("operator", SLAVE, "worker report", task="t1")
    inbox.close(item.id, "sw-slave-1", "handoff", target)
    _settle_peer_mail(inbox, SLUG, swarm, {"sw-eng-1"}, [receiver], inbox.open_items_of([target]))
    moved = inbox.get(item.id)
    assert (moved.address, moved.state, moved.task) == (target, "pending", "t2")
    master = inbox.close(item.id, "sw-eng-1", "handoff", FRONT)
    assert master is not None and master.task == ""


@pytest.mark.feature("inbox-close-outcomes")
def test_handoff_cannot_delegate_through_an_observe_only_link(swarm: RedisStore) -> None:
    from scripts.inbox.store import InboxError

    target = "eng-1@sw"
    swarm.put_agent(SLUG, AgentRecord("sw-eng-1", "eng", "t2", seat=target, state="working"))
    swarm.seats.occupy(target, "sw-eng-1", at=2)
    swarm.update(SLUG, links=[{"from": "slave", "to": "eng-1", "kind": "can-observe"}])
    inbox = InboxStore(swarm.redis)
    item = inbox.send("operator", SLAVE, "worker report")
    with pytest.raises(InboxError, match="can only observe"):
        inbox.close(item.id, "sw-slave-1", "handoff", target)
    assert inbox.get(item.id) == item
    assert inbox.pending_mail(target) == []


@pytest.mark.feature("inbox-close-outcomes")
@pytest.mark.parametrize("change", ["prior", "retired", "requested"])
def test_handoff_checks_the_closing_masters_ownership(
    swarm: RedisStore, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    from scripts.inbox.store import InboxError
    from scripts.swarm_v2 import master_fence, masters

    inbox = InboxStore(swarm.redis)
    item = inbox.send("operator", SECOND, "worker report")
    checks = []

    def refuse(store: InboxStore, actor: str, target: str) -> None:
        assert (store, actor, target) == (inbox, "sw-master-2", SLAVE)
        if checks or change == "prior":
            raise InboxError("another master owns the claimant")
        checks.append(actor)
        if change == "retired":
            masters.MasterSeats(swarm.redis).retire(SLUG, SECOND, 1)
        else:
            swarm.redis.hset(swarm.key(SLUG, "master-retire-requests"), actor, '{"reason":"scale down"}')

    monkeypatch.setattr(master_fence, "check_send", refuse)
    with pytest.raises(InboxError, match="another master"):
        inbox.close(item.id, "sw-master-2", "handoff", SLAVE)
    assert inbox.get(item.id) == item
    assert inbox.pending_mail(SLAVE) == []


@pytest.mark.feature("inbox-close-outcomes")
def test_live_handoff_preserves_close_permissions_and_state_guards(swarm: RedisStore) -> None:
    from scripts.inbox.store import InboxError

    inbox = InboxStore(swarm.redis)
    item = inbox.send("operator", SLAVE, "worker report")
    with pytest.raises(InboxError, match="belongs to"):
        inbox.close(item.id, "stranger", "handoff", FRONT)
    assert inbox.close(item.id, "sw-slave-1", "handoff", FRONT, only_from=("confirmed",)) is None
    assert inbox.get(item.id) == item
    inbox.close(item.id, "sw-slave-1", "done", "reviewed")
    with pytest.raises(InboxError, match="is closed"):
        inbox.close(item.id, "sw-slave-1", "handoff", FRONT)
    assert inbox.settle(item.id, "sw-slave-1", "handoff", FRONT) is None
    assert inbox.pending_mail(FRONT) == []


@pytest.mark.feature("inbox-close-outcomes")
def test_replaying_a_live_handoff_does_not_transfer_it_twice(swarm: RedisStore) -> None:
    from scripts.inbox import cli, outbox
    from scripts.inbox.store import DuplicateItem, InboxError

    inbox = InboxStore(swarm.redis)
    item = inbox.send("operator", SLAVE, "worker report")
    args = {"kind": "handoff", "detail": f" {SECOND} "}
    record = outbox.record("close", "sw-slave-1", args, item=item.id)
    assert cli.apply(inbox, record) == {"id": item.id, "state": "pending", "reason": f"handed off to {SECOND}"}
    history = inbox.history(item.id)
    with pytest.raises(DuplicateItem):
        cli.apply(inbox, record)
    with pytest.raises(InboxError, match="belongs to"):
        cli.apply(inbox, {**record, "by": "stranger"})
    assert inbox.history(item.id) == history
    assert [row.id for row in inbox.pending_mail("sw-master-2")] == [item.id]
    assert inbox.pending_mail("sw-slave-1") == []


@pytest.mark.feature("inbox-close-outcomes")
@pytest.mark.parametrize("by_sender", [True, False])
@pytest.mark.parametrize("hive", ["", "m1"])
def test_replaying_a_received_handoff_preserves_the_receipt(swarm: RedisStore, by_sender: bool, hive: str) -> None:
    from scripts.hive import auth
    from scripts.inbox import cli, outbox
    from scripts.inbox.store import DuplicateItem

    source, receiver = SLAVE, "sw-slave-1"
    if hive:
        swarm.redis.hset(f"{auth.PREFIX}:member:{hive}", mapping={"name": hive, "ledger": "digest"})
        swarm.redis.sadd(auth.INDEX, hive)
        source, receiver = "eng-1@sw", swarm.next_name(SLUG, "eng")
        swarm.start_execution(SLUG, AgentRecord(receiver, "eng", "t1", seat=source, hive=hive, state="working"))
        swarm.seats.occupy(source, receiver, at=1)
    actor = "operator" if by_sender else receiver
    target = InboxStore(swarm.redis, world="")
    inbox = target.home_store(source)
    assert inbox.world == hive
    item = inbox.send("operator", source, "worker report")
    record = outbox.record("close", actor, {"kind": "handoff", "detail": FRONT}, item=item.id)
    cli.apply(inbox, record)
    received = target.read(item.id, "sw-master-1")
    history = target.history(item.id)
    with pytest.raises(DuplicateItem):
        cli.apply(inbox, record)
    assert target.get(item.id) == received
    assert target.history(item.id) == history
    assert target.pending_mail(FRONT) == []
    target.close(item.id, "sw-master-1", "handoff", source)
    assert inbox.get(item.id).address == source
    with pytest.raises(DuplicateItem):
        cli.apply(inbox, record)
    assert inbox.get(item.id).address == source
    fresh = outbox.record("close", actor, {"kind": "handoff", "detail": FRONT}, item=item.id)
    assert cli.apply(inbox, fresh)["state"] == "pending"
    assert target.get(item.id).address == FRONT


@pytest.mark.feature("inbox-close-outcomes")
@pytest.mark.parametrize("change", ["exit", "occupant", "agent", "seat"])
def test_handoff_rechecks_a_receiver_that_changes_before_commit(
    swarm: RedisStore, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    inbox = InboxStore(swarm.redis)
    item = inbox.send("operator", SLAVE, "worker report")
    stage = inbox.stage_pending
    attempts = []

    def leave_before_commit(pipe: Any, row: Any, address: str) -> None:
        attempts.append(address)
        if change == "exit":
            swarm.seats.record_exit("sw-master-1", FRONT, "stopped")
        elif change == "occupant":
            swarm.seats.occupy(FRONT, "unregistered", at=2)
        elif change == "agent":
            swarm.put_agent(SLUG, AgentRecord("sw-master-1", "master", "master", seat=FRONT, state="ended"))
        else:
            swarm.seats.occupy("master-3@sw", "sw-master-1", at=2)
        stage(pipe, row, address)

    monkeypatch.setattr(inbox, "stage_pending", leave_before_commit)
    moved = inbox.close(item.id, "sw-slave-1", "handoff", FRONT)
    assert attempts == [FRONT]
    assert moved is not None and (moved.address, moved.state) == (SLAVE, "handed_off")
    assert inbox.pending_mail(FRONT) == []
    assert [entry["state"] for entry in inbox.history(item.id)] == ["pending", "handed_off"]


@pytest.mark.parametrize("masters", [1, 2])
@pytest.mark.feature("slave-seat-delivery")
def test_unread_slave_escalation_reaches_a_master_with_a_paired_live_slave(swarm: RedisStore, masters: int) -> None:
    if masters == 1:
        swarm.put_agent(SLUG, AgentRecord("sw-master-2", "master", "master", seat=SECOND, state="finished"))
    inbox = InboxStore(swarm.redis, session_id="slave-session")
    item = inbox.send("eng@abcdef-0001", SLAVE, "unread work")
    agents = swarm.agents(SLUG)
    wake.wake_pass(inbox, SLUG, agents, FakeHerdr({}), FakeLedger(), item.created_at + 300_000, 300_000)
    raised = [row for seat in (FRONT, SECOND) for row in inbox.inbox(seat)]
    assert len(raised) == 1
    assert raised[0].ref == f"inbox-escalation:{item.id}"
    assert raised[0].sender == "swarm"
    assert raised[0].address in (FRONT, SECOND)
    assert all(row.ref != raised[0].ref for row in inbox.inbox(SLAVE))
    receiver = swarm.seats.occupant(raised[0].address).occupant
    assert inbox.deliver(raised[0].id, receiver) is not None


@pytest.mark.parametrize("escalation", [False, True])
@pytest.mark.feature("slave-seat-delivery")
def test_pool_redirect_preserves_escalations_while_routing_ordinary_work_to_slaves(
    swarm: RedisStore, escalation: bool
) -> None:
    swarm.put_agent(SLUG, AgentRecord("sw-slave-1", "slave", "slave", seat=SLAVE, state="finished"))
    inbox = InboxStore(swarm.redis)
    ref = "inbox-escalation:unread" if escalation else "scheduled:work"
    items = [inbox.send("swarm", FRONT, f"work {n}", ref=ref) for n in range(2)]
    expected = [FRONT, SECOND] if escalation else [SLAVE, "slave-2@sw"]
    assert [inbox.get(item.id).address for item in items] == expected
    assert [inbox.get(item.id).ref for item in items] == [ref, ref]


def _strand(inbox: InboxStore, item_id: str) -> None:
    item = inbox.get(item_id)
    with inbox.redis.pipeline() as pipe:
        pipe.zrem(inbox.key("pending", item.address), item.id)
        pipe.srem(inbox.key("waiting"), item.address)
        pipe.sadd(inbox.key("indexed"), item.address)
        pipe.zadd(inbox.pool.key(""), {item.id: item.sequence})
        pipe.sadd(inbox.key("pools"), "")
        pipe.execute()


@pytest.mark.feature("slave-seat-delivery")
def test_pool_maintenance_recovers_stranded_slave_mail_once(swarm: RedisStore) -> None:
    inbox = InboxStore(swarm.redis)
    item = inbox.send("eng@abcdef-0001", SLAVE, "stranded work")
    _strand(inbox, item.id)
    assert inbox.pending_mail("sw-slave-1") == []
    assert [row.id for row in inbox.pool.distribute_all()] == [item.id]
    assert inbox.pool.distribute_all() == []
    assert [row.id for row in inbox.pending_mail("sw-slave-1")] == [item.id]
    assert inbox.redis.zcard(inbox.pool.key("")) == 0
    assert not inbox.redis.sismember(inbox.key("pools"), "")
    assert inbox.redis.get(inbox.key("open-size", SLAVE)) == "1"
    assert inbox.deliver(item.id, "sw-slave-1") is not None


@pytest.mark.parametrize("state", ["delivered", "confirmed", "done", "missing"])
@pytest.mark.feature("slave-seat-delivery")
def test_pool_recovery_drops_stale_entries_without_reopening_mail(swarm: RedisStore, state: str) -> None:
    inbox = InboxStore(swarm.redis)
    item = inbox.send("eng@abcdef-0001", SLAVE, "old work")
    _strand(inbox, item.id)
    key = inbox.key("item", item.id)
    if state == "missing":
        inbox.redis.delete(key)
    else:
        inbox.redis.hset(key, "state", state)
    assert inbox.pool.distribute_all() == []
    assert inbox.redis.zcard(inbox.pool.key("")) == 0
    assert inbox.redis.zcard(inbox.key("pending", SLAVE)) == 0
    assert inbox.redis.hget(key, "state") == (None if state == "missing" else state)


@pytest.mark.feature("slave-seat-delivery")
def test_pool_recovery_retries_an_item_changed_before_commit(
    swarm: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    inbox = InboxStore(swarm.redis)
    item = inbox.send("eng@abcdef-0001", SLAVE, "racing work")
    _strand(inbox, item.id)
    stage = inbox.stage_pending
    changed = False

    def settle_before_stage(pipe: Any, row: Any, address: str) -> None:
        nonlocal changed
        if not changed:
            changed = True
            inbox.redis.hset(inbox.key("item", item.id), "state", "done")
        stage(pipe, row, address)

    monkeypatch.setattr(inbox, "stage_pending", settle_before_stage)
    assert inbox.pool.distribute_all() == []
    assert changed
    assert inbox.get(item.id).state == "done"
    assert inbox.redis.zcard(inbox.key("pending", SLAVE)) == 0
    assert inbox.redis.zcard(inbox.pool.key("")) == 0


@pytest.mark.feature("slave-seat-delivery")
def test_empty_pool_claim_restores_the_actual_pending_index(swarm: RedisStore) -> None:
    inbox = InboxStore(swarm.redis)
    item = inbox.send("eng@abcdef-0001", SLAVE, "stranded work")
    _strand(inbox, item.id)
    recovered = MasterPool._try_claim(inbox.pool, "", [], None)
    assert isinstance(recovered, Item)
    assert recovered.id == item.id
    assert inbox.redis.zscore(inbox.pool.key(""), item.id) is None
    assert inbox.redis.zscore(inbox.key("pending", SLAVE), item.id) == item.created_at
    assert inbox.get(item.id).address == SLAVE
    assert inbox.get(item.id).state == "pending"


@pytest.mark.feature("slave-seat-delivery")
def test_pool_claim_keeps_escalation_at_its_selected_master(swarm: RedisStore, monkeypatch: pytest.MonkeyPatch) -> None:
    inbox = InboxStore(swarm.redis)
    with monkeypatch.context() as held:
        held.setattr(inbox.pool, "distribute", lambda slug: [])
        item = inbox.send("swarm", FRONT, "unread slave work", ref="inbox-escalation:unread")
    claimed = MasterPool._try_claim(inbox.pool, SLUG, [FRONT], None)
    assert isinstance(claimed, Item)
    assert claimed.id == item.id
    assert claimed.address == FRONT
    assert inbox.get(item.id).address == FRONT
    assert inbox.redis.zscore(inbox.key("pending", FRONT), item.id) == item.created_at
    assert inbox.redis.zcard(inbox.key("pending", SLAVE)) == 0


@pytest.mark.feature("slave-master-seat-loop")
@pytest.mark.parametrize("selected", [FRONT, SECOND])
@pytest.mark.parametrize(
    "sender", ["slave", "master", "slave@abcdef-0001", "slave-2@sw", "master@abcdef-0001", "master-2@sw"]
)
def test_pool_claim_keeps_slave_and_master_senders_at_a_master(
    swarm: RedisStore, monkeypatch: pytest.MonkeyPatch, selected: str, sender: str
) -> None:
    inbox = InboxStore(swarm.redis)
    with monkeypatch.context() as held:
        held.setattr(inbox.pool, "distribute", lambda slug: [])
        item = inbox.send(sender, FRONT, "reach a master")
    claimed = MasterPool._try_claim(inbox.pool, SLUG, [selected], None)
    assert isinstance(claimed, Item)
    assert claimed.id == item.id
    assert claimed.address == selected
    assert claimed.sender == sender
    assert inbox.get(item.id).address == selected
    assert inbox.redis.zscore(inbox.key("pending", selected), item.id) == item.created_at
    assert inbox.redis.zcard(inbox.key("pending", SLAVE)) == 0
    assert inbox.redis.zcard(inbox.key("pending", "slave-2@sw")) == 0


@pytest.mark.feature("slave-master-seat-loop")
@pytest.mark.parametrize("sender", ["slave@abcdef-0001", "master@abcdef-0001"])
def test_slave_and_master_senders_keep_a_live_explicit_backend_master(swarm: RedisStore, sender: str) -> None:
    inbox = InboxStore(swarm.redis)
    item = inbox.send(sender, SECOND, "reach the backend master")
    assert item.address == SECOND
    assert inbox.get(item.id).address == SECOND
    assert inbox.redis.zscore(inbox.key("pending", SECOND), item.id) == item.created_at
    assert inbox.redis.zcard(inbox.key("pending", "slave-2@sw")) == 0


@pytest.mark.feature("slave-master-seat-loop")
@pytest.mark.parametrize("fresh", [False, True])
def test_master_cron_pool_fallback_reaches_the_selected_masters_slave(
    swarm: RedisStore, monkeypatch: pytest.MonkeyPatch, fresh: bool
) -> None:
    swarm.redis.hdel(swarm.seats.key(SLAVE), "occupant")
    inbox = InboxStore(swarm.redis, scheduler_cron=True)
    with monkeypatch.context() as held:
        held.setattr(inbox.pool, "distribute", lambda slug: [])
        item = inbox.send("master@abcdef-0001", FRONT, "scheduled master work")
    assert item.scheduler_cron is True
    claiming = InboxStore(swarm.redis) if fresh else inbox
    claimed = MasterPool._try_claim(claiming.pool, SLUG, [SECOND], None)
    assert isinstance(claimed, Item)
    assert claimed.id == item.id
    assert claimed.address == "slave-2@sw"
    assert claimed.scheduler_cron is True
    assert inbox.get(item.id).address == "slave-2@sw"
    assert inbox.redis.zscore(inbox.key("pending", "slave-2@sw"), item.id) == item.created_at
    assert inbox.redis.zcard(inbox.key("pending", SECOND)) == 0


@pytest.mark.feature("slave-master-seat-loop")
@pytest.mark.parametrize("sender", ["engineer@abcdef-0001", "masterful@sw", "slaveholder@sw"])
def test_ordinary_pool_sender_still_reaches_a_slave(
    swarm: RedisStore, monkeypatch: pytest.MonkeyPatch, sender: str
) -> None:
    swarm.redis.hdel(swarm.seats.key(SLAVE), "occupant")
    inbox = InboxStore(swarm.redis)
    with monkeypatch.context() as held:
        held.setattr(inbox.pool, "distribute", lambda slug: [])
        item = inbox.send(sender, FRONT, "ordinary work")
    claimed = MasterPool._try_claim(inbox.pool, SLUG, [SECOND], None)
    assert isinstance(claimed, Item)
    assert claimed.address == "slave-2@sw"
    assert claimed.scheduler_cron is False
    assert inbox.get(item.id).address == "slave-2@sw"
    assert inbox.redis.zscore(inbox.key("pending", "slave-2@sw"), item.id) == item.created_at
    assert inbox.redis.zcard(inbox.key("pending", SECOND)) == 0


@pytest.mark.feature("slave-master-seat-loop")
def test_legacy_pool_item_defaults_to_an_ordinary_master_message(
    swarm: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    inbox = InboxStore(swarm.redis)
    with monkeypatch.context() as held:
        held.setattr(inbox.pool, "distribute", lambda slug: [])
        item = inbox.send("master@abcdef-0001", FRONT, "legacy master work")
    swarm.redis.hdel(inbox.key("item", item.id), "scheduler_cron")
    assert InboxStore(swarm.redis).get(item.id).scheduler_cron is False
    claimed = MasterPool._try_claim(InboxStore(swarm.redis).pool, SLUG, [FRONT], None)
    assert isinstance(claimed, Item)
    assert claimed.address == FRONT
    assert claimed.scheduler_cron is False
    assert inbox.redis.zscore(inbox.key("pending", FRONT), item.id) == item.created_at
    assert inbox.redis.zcard(inbox.key("pending", SLAVE)) == 0


@pytest.mark.feature("slave-master-seat-loop")
@pytest.mark.parametrize("cron", [False, True])
def test_scheduler_provenance_keeps_the_legacy_wire_shape_when_false(swarm: RedisStore, cron: bool) -> None:
    inbox = InboxStore(swarm.redis, scheduler_cron=cron)
    item = inbox.send("operator", FRONT, "wire compatibility")
    raw = swarm.redis.hgetall(inbox.key("item", item.id))
    assert raw.get("scheduler_cron") == ("True" if cron else None)
    assert raw["fyi"] == "False"
    assert InboxStore(swarm.redis).get(item.id).scheduler_cron is cron


@pytest.mark.feature("slave-seat-delivery")
def test_direct_reroute_preserves_escalation_provenance(swarm: RedisStore) -> None:
    from scripts.swarm_v2.slave_seats import reroute_item

    assert reroute_item(swarm.redis, "swarm", FRONT, ref="inbox-escalation:unread") == FRONT
    assert reroute_item(swarm.redis, "swarm", FRONT, ref="scheduled:work") == SLAVE


def _confirmed_slave_item(swarm: RedisStore, monkeypatch: pytest.MonkeyPatch, text: str) -> tuple[InboxStore, Item]:
    from scripts.inbox import cli

    inbox = InboxStore(swarm.redis, session_id="slave-session")
    monkeypatch.setattr(cli, "connect", lambda: inbox)
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", "sw-slave-1")
    item = inbox.send("eng@abcdef-0001", FRONT, text)
    assert item.address == SLAVE
    assert inbox.deliver(item.id, "sw-slave-1") is not None
    assert inbox.confirm(item.id, "sw-slave-1") is not None
    return inbox, item


@pytest.mark.feature("inbox-handoff-address-and-reason")
def test_cli_handoff_with_words_after_the_seat_moves_the_item_and_keeps_the_words(
    swarm: RedisStore, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import json

    from scripts.inbox import cli

    inbox, item = _confirmed_slave_item(swarm, monkeypatch, "ten minute check")
    capsys.readouterr()
    assert cli.main(["close", item.id, "handoff", FRONT, "doc", "check", "is", "yours"]) == 0
    reason = f"handed off to {FRONT} doc check is yours"
    assert json.loads(capsys.readouterr().out) == {"id": item.id, "state": "pending", "reason": reason}
    moved = inbox.get(item.id)
    assert (moved.address, moved.state, moved.reason) == (FRONT, "pending", reason)
    assert [row.id for row in inbox.pending_mail("sw-master-1")] == [item.id]
    assert inbox.open_mail("sw-slave-1") == []


@pytest.mark.feature("inbox-handoff-address-and-reason")
def test_cli_handoff_to_a_seat_without_a_receiver_says_nothing_was_delivered(
    swarm: RedisStore, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import json

    from scripts.inbox import cli

    target = "eng-9@sw"
    inbox, item = _confirmed_slave_item(swarm, monkeypatch, "ten minute check")
    capsys.readouterr()
    assert cli.main(["close", item.id, "handoff", target, "please", "take", "it"]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["state"] == "handed_off"
    assert printed["reason"] == f"handed off to {target} please take it"
    assert printed["delivered"] is False
    assert printed["note"] == f"nothing was delivered: {target} has no live receiver, so the item is only closed here"
    assert inbox.get(item.id).address == SLAVE
    assert inbox.pending_mail(target) == []


@pytest.mark.feature("inbox-handoff-address-and-reason")
def test_cli_handoff_to_an_agent_name_says_nothing_was_delivered(
    swarm: RedisStore, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import json

    from scripts.inbox import cli

    inbox, item = _confirmed_slave_item(swarm, monkeypatch, "ten minute check")
    capsys.readouterr()
    assert cli.main(["close", item.id, "handoff", "sw-eng-1"]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert (printed["state"], printed["reason"]) == ("handed_off", "handed off to sw-eng-1")
    assert printed["delivered"] is False
    assert inbox.get(item.id).state == "handed_off"
