from types import SimpleNamespace

import pytest

from scripts.events.redis_state import RedisStateStore
from scripts.inbox.store import InboxStore, Item
from scripts.scheduler.slots import InboxSlot
from scripts.swarm.master_loop import deliver, item_id, ref
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from scripts.swarm_v2.slave_seats import reroute_item
from scripts.tick.adapters.fakes import FakeInbox
from scripts.tick.deadline import Deadline

pytestmark = pytest.mark.unit

SLUG = "sw"
FRONT = f"master@{SLUG}"
SECOND = f"master-2@{SLUG}"
SLAVE_FRONT = f"slave@{SLUG}"
NAMED_SLAVE = "slave@abcdef-0001"
WORKER = "engineer@abcdef-0002"


def _client(server):
    from tests.store_double import StoreDouble

    return StoreDouble(server)


@pytest.fixture
def server():
    from tests.store_double import StoreServer

    return StoreServer()


@pytest.fixture
def swarm(server):
    store = RedisStore(_client(server))
    store.create(SwarmConfig(SLUG, "/repo", max_eng=1, max_ci=1))
    return store


@pytest.mark.feature("slave-inbox-reroute")
def test_inbox_reroute_sends_non_operator_items_to_the_live_slave(swarm: RedisStore) -> None:
    swarm.put_agent(SLUG, AgentRecord("sw-slave-1", "slave", "slave", seat=SLAVE_FRONT, state="working"))
    swarm.seats.occupy(SLAVE_FRONT, "sw-slave-1", at=1)
    assert reroute_item(swarm.redis, "eng@abcdef-0001", FRONT) == SLAVE_FRONT
    assert reroute_item(swarm.redis, "operator", FRONT) == FRONT
    assert reroute_item(swarm.redis, SECOND, FRONT) == FRONT
    assert reroute_item(swarm.redis, SLAVE_FRONT, FRONT) == FRONT


@pytest.mark.feature("slave-inbox-reroute")
def test_inbox_reroute_keeps_items_with_the_master_when_no_slave_is_live(swarm) -> None:
    assert reroute_item(swarm.redis, "eng@abcdef-0001", FRONT) == FRONT


@pytest.mark.feature("slave-inbox-reroute")
@pytest.mark.parametrize("sender", ["eng@abcdef-0001", "swarm-cron"])
def test_send_reroutes_a_masters_item_to_its_live_slave(swarm: RedisStore, sender: str) -> None:
    swarm.put_agent(SLUG, AgentRecord("sw-slave-1", "slave", "slave", seat=SLAVE_FRONT, state="working"))
    swarm.seats.occupy(FRONT, "sw-master-1", at=1)
    swarm.seats.occupy(SLAVE_FRONT, "sw-slave-1", at=1)
    inbox = InboxStore(swarm.redis, session_id="s1")
    item = inbox.send(sender, FRONT, "status check")
    assert item.address == SLAVE_FRONT


@pytest.mark.feature("master-loop-deliver-accepts-slave")
def test_deliver_accepts_the_rerouted_slave_address() -> None:
    answered = SimpleNamespace(id=item_id(SLUG, None), ref=ref(SLUG, None), address=SLAVE_FRONT)
    inbox = FakeInbox(answers={"send": answered})
    sent = deliver(inbox, Deadline.after(5), SLUG, None, "duties")
    assert sent.accepted is True
    assert sent.line == f"sent the master loop duties to {SLAVE_FRONT}"


@pytest.mark.feature("master-loop-confirms-pooled-item")
@pytest.mark.parametrize(
    ("address", "named", "accepted"),
    [
        (SECOND, ref(SLUG, None), True),
        (f"slave-2@{SLUG}", ref(SLUG, None), True),
        (f"eng-3@{SLUG}", ref(SLUG, None), True),
        (SECOND, "elsewhere", False),
        ("master-2@other", ref(SLUG, None), False),
        (f"master-2@x{SLUG}", ref(SLUG, None), False),
        ("master@323133-1471", ref(SLUG, None), False),
        (WORKER, ref(SLUG, None), False),
    ],
)
def test_deliver_accepts_its_own_item_at_any_seat_of_the_swarm_only(address: str, named: str, accepted: bool) -> None:
    answered = SimpleNamespace(id=item_id(SLUG, None), ref=named, address=address)
    inbox = FakeInbox(answers={"send": answered})
    assert deliver(inbox, Deadline.after(5), SLUG, None, "duties")[0] is accepted


def _cron_inbox(swarm: RedisStore, master: str = FRONT, slave: str = SLAVE_FRONT, state: str = "working") -> InboxStore:
    swarm.put_agent(SLUG, AgentRecord("master@abcdef-0001", "master", "master", seat=master, state="working"))
    swarm.seats.occupy(master, "master@abcdef-0001", at=1)
    if state != "missing":
        swarm.put_agent(SLUG, AgentRecord("sw-slave-1", "slave", "slave", seat=slave, state=state))
    swarm.seats.occupy(slave, "sw-slave-1", at=1)
    return InboxStore(swarm.redis, session_id="s1")


@pytest.mark.feature("slave-inbox-reroute")
@pytest.mark.parametrize("master,slave", [(FRONT, SLAVE_FRONT), (SECOND, "slave-2@sw")])
@pytest.mark.parametrize("target", ["seat", "agent"])
@pytest.mark.parametrize("owner", ["master@323133-1471", "agentihooks-master-seat-crons"])
def test_master_owned_scheduler_cron_reaches_live_slave(
    swarm: RedisStore, master: str, slave: str, target: str, owner: str
) -> None:
    inbox = _cron_inbox(swarm, master, slave)
    address = master if target == "seat" else "master@abcdef-0001"
    slot = InboxSlot(address)
    event = {"kind": "cron", "owner": owner, "payload": "gdoc sweep"}
    state = RedisStateStore(swarm.redis, "scheduler")
    slot.deliver(event, "cron-delivery", state)
    slot.deliver(event, "cron-delivery", state)
    items = inbox.pending_items(slave)
    assert len(items) == 1
    assert (items[0].id, items[0].sender, items[0].text) == ("cron-delivery", owner, "gdoc sweep")
    assert inbox.pending_items(master) == []


@pytest.mark.feature("slave-inbox-reroute")
@pytest.mark.parametrize(
    "kind,owner,state,expected",
    [
        ("cron", "operator", "working", FRONT),
        ("cron", SLAVE_FRONT, "working", FRONT),
        ("timer", "master@323133-1471", "working", FRONT),
        ("", "master@323133-1471", "working", FRONT),
        ("cron", "master@323133-1471", "finished", FRONT),
        ("cron", "master@323133-1471", "ended", FRONT),
        ("cron", "master@323133-1471", "missing", FRONT),
        ("timer", "eng@abcdef-0001", "working", SLAVE_FRONT),
    ],
)
def test_scheduler_delivery_preserves_sender_and_liveness_exclusions(
    swarm: RedisStore, kind: str, owner: str, state: str, expected: str
) -> None:
    inbox = _cron_inbox(swarm, state=state)
    event = {"kind": kind, "owner": owner, "payload": "status check"}
    InboxSlot(FRONT).deliver(event, "preserved-delivery", RedisStateStore(swarm.redis, "scheduler"))
    items = inbox.pending_items(expected)
    assert len(items) == 1
    assert (items[0].sender, items[0].text) == (owner, "status check")


@pytest.mark.feature("slave-inbox-reroute")
def test_real_master_message_stays_with_master(swarm: RedisStore) -> None:
    inbox = _cron_inbox(swarm)
    item = inbox.send("master@323133-1471", FRONT, "direct master request")
    assert item.address == FRONT
    assert inbox.pending_items(SLAVE_FRONT) == []


def _worker_reply(swarm: RedisStore, seat: str, state: str, successor: bool = False) -> Item:
    """A worker's reply to a message its slave sent, once that slave reached the state and a successor sits or not."""
    swarm.put_agent(SLUG, AgentRecord(NAMED_SLAVE, "slave", "slave", seat=seat, state="working"))
    swarm.seats.occupy(seat, NAMED_SLAVE, at=1)
    inbox = InboxStore(swarm.redis, session_id="s1")
    asked = inbox.send(NAMED_SLAVE, WORKER, "take the task")
    if state == "missing":
        swarm.drop_agent(SLUG, NAMED_SLAVE)
    else:
        swarm.put_agent(SLUG, AgentRecord(NAMED_SLAVE, "slave", "slave", seat=seat, state=state))
    if successor:
        swarm.put_agent(SLUG, AgentRecord("slave@abcdef-0003", "slave", "slave", seat=seat, state="working"))
        swarm.seats.occupy(seat, "slave@abcdef-0003", at=2)
    return inbox.reply(asked.id, WORKER, "taken")


@pytest.mark.feature("slave-inbox-reroute")
@pytest.mark.parametrize("seat", [SLAVE_FRONT, "slave-2@sw"])
def test_a_workers_reply_stays_with_the_live_slave_session_it_answers(swarm: RedisStore, seat: str) -> None:
    answer = _worker_reply(swarm, seat, "working")
    assert answer.address == NAMED_SLAVE
    assert [item.text for item in InboxStore(swarm.redis).pending_items(NAMED_SLAVE)] == ["taken"]


@pytest.mark.feature("slave-inbox-reroute")
@pytest.mark.parametrize("seat,master", [(SLAVE_FRONT, FRONT), ("slave-2@sw", SECOND)])
@pytest.mark.parametrize("state", ["finished", "ended", "missing"])
@pytest.mark.parametrize("successor", [True, False])
def test_a_workers_reply_to_a_gone_slave_session_goes_to_its_seat_or_that_seats_master(
    swarm: RedisStore, seat: str, master: str, state: str, successor: bool
) -> None:
    answer = _worker_reply(swarm, seat, state, successor)
    assert answer.address == (seat if successor else master)


@pytest.mark.feature("slave-inbox-reroute")
def test_a_reply_to_a_slave_session_that_never_held_a_seat_keeps_its_name(swarm: RedisStore) -> None:
    assert reroute_item(swarm.redis, WORKER, NAMED_SLAVE) == NAMED_SLAVE


@pytest.mark.feature("slave-inbox-reroute")
def test_master_owned_cron_keeps_provenance_across_inbox_worlds(
    swarm: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    _cron_inbox(swarm)
    monkeypatch.setattr(InboxStore, "home", lambda self, address: "away")
    event = {"kind": "cron", "owner": "master@323133-1471", "payload": "gdoc sweep"}
    InboxSlot(FRONT).deliver(event, "world-delivery", RedisStateStore(swarm.redis, "scheduler"))
    inbox = InboxStore(swarm.redis, world="away")
    items = inbox.pending_items(SLAVE_FRONT)
    assert len(items) == 1
    assert (items[0].sender, items[0].text) == ("master@323133-1471", "gdoc sweep")
    assert inbox.pending_items(FRONT) == []


@pytest.mark.feature("slave-inbox-reroute")
def test_scheduler_cron_preserves_connected_inbox_storage(swarm: RedisStore, monkeypatch: pytest.MonkeyPatch) -> None:
    _cron_inbox(swarm)
    inbox = InboxStore(
        swarm.redis,
        world="chosen",
        persist=lambda pipe: pipe.set("cron-proof:persisted", "yes"),
    )
    monkeypatch.setattr("scripts.scheduler.slots._inbox", lambda state: inbox)
    monkeypatch.setattr("scripts.hive.scope.member", lambda environ=None: "member")
    monkeypatch.setattr(InboxStore, "home", lambda self, address: "chosen")
    event = {"kind": "cron", "owner": "master@323133-1471", "payload": "gdoc sweep"}
    InboxSlot(FRONT).deliver(event, "storage-delivery", RedisStateStore(swarm.redis, "scheduler"))
    items = inbox.pending_items(SLAVE_FRONT)
    assert len(items) == 1
    assert (items[0].sender, items[0].text) == ("master@323133-1471", "gdoc sweep")
    assert swarm.redis.get("cron-proof:persisted") == "yes"
    assert InboxStore(swarm.redis, world="member").pending_items(SLAVE_FRONT) == []
