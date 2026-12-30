from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.inbox import cli as inbox_cli
from scripts.inbox import store as inbox_store
from scripts.inbox.store import DuplicateItem, InboxError, InboxStore
from scripts.swarm import delivery, fresh_proof, ledger_client, seat_fence
from scripts.swarm.ledger_client import LedgerClient, LedgerRefused, LedgerUnreachable
from scripts.swarm.store import AgentRecord
from scripts.swarm_ledger import ledger_crossings
from scripts.swarm_v2 import master_fence, masters
from scripts.swarm_v2.masters_channel import MastersChannel
from tests import sv2_mst04_cases as cases
from tests.sv2_mst04_cases import ENGINEER, LEAD, LEAD_NAME, SECOND, SECOND_NAME, SLUG

pytestmark = pytest.mark.unit

core: Any = cases.core
HOLDER = f"eng-1@{SLUG}"
TASK = "tasks/t1"
THIRD = f"master-3@{SLUG}"
NAMESAKE_SEAT = f"eng-2@{SLUG}"


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    """Two live masters, and an engineer who holds a task in the front door's phase; the ledger client writes through
    the fence the ledger service runs."""
    monkeypatch.setattr(core, "LEDGER_DIR", tmp_path / "ledgers")
    core.LEDGER_DIR.mkdir()
    built: Any = cases.World()
    built.store.names.adopt(SLUG, "abcdef", SLUG, "repo")
    built.store.put_agent(SLUG, AgentRecord(ENGINEER, "eng", "t1", pane_id="p-eng", seat=HOLDER))
    built.store.seats.occupy(HOLDER, ENGINEER, 1)

    def call(_client: LedgerClient, slug: str, ops: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        assert slug == SLUG
        for op in ops or []:
            core.check_op(op)
            wrote = built.write(op)
            if not wrote["accepted"]:
                raise LedgerRefused("; ".join(wrote["warnings"]))
        return built.doc()

    monkeypatch.setattr(LedgerClient, "_call", call)
    return built


def inbox(world: Any) -> InboxStore:
    return InboxStore(world.redis, session_id="s1")


def send(world: Any, by: str, address: str = HOLDER, item: str = "i-order") -> dict[str, Any]:
    args = {"address": address, "text": "Repair the red round", "fyi": False}
    return inbox_cli.apply(inbox(world), {"op": "send", "by": by, "item": item, "args": args})


def slave(world: Any, bare: str) -> str:
    name: str = world.store.names.next(SLUG, "slave")
    world.store.put_agent(SLUG, AgentRecord(name, "slave", bare, seat=f"{bare}@{SLUG}"))
    world.store.seats.occupy(f"{bare}@{SLUG}", name, 1)
    return name


def third(world: Any) -> str:
    masters.MasterSeats(world.redis).set_count(SLUG, 3)
    name: str = world.store.names.next(SLUG, "master")
    world.seat(name, THIRD)
    return name


def recorded(world: Any) -> list[tuple[str, str, str, str]]:
    return [(row["owner"], row["seat"], row["by"], row["message"]) for row in world.cross().get(TASK, [])]


def lines(world: Any, seat: str = LEAD) -> list[tuple[str, bool, str]]:
    return [(item.sender, item.fyi, item.text) for item in inbox(world).inbox(seat)]


def posted(world: Any) -> list[tuple[str, str, str]]:
    return [(post.seat, post.by, post.text) for post in MastersChannel(world.redis).read(SLUG, world.lead)]


def line(writer: str, message: str) -> str:
    return f"{writer} messaged the holder of {TASK} for {LEAD} in message {message}"


@pytest.mark.feature("live-master-messages-any-holder")
def test_ten_crossings_within_a_minute_start_no_turn_and_one_read_names_all_ten_tasks(world: Any) -> None:
    tasks = [f"flood-{number}" for number in range(10)]
    for number, task in enumerate(tasks, 11):
        added = {"op": "task_add", "id": f"add-{task}", "by": "swarm", "task": task, "title": task, "lane": "eng"}
        assert world.write(added | {"phase": "p1"})["accepted"]
        name, seat = f"engineer@abcdef-00{number}", f"eng-{number}@{SLUG}"
        world.store.put_agent(SLUG, AgentRecord(name, "eng", task, pane_id=f"p-{task}", seat=seat))
        world.store.seats.occupy(seat, name, 1)
        send(world, SECOND_NAME, seat, f"i-{task}")

    assert lines(world) == []
    posts = MastersChannel(world.redis).unread(SLUG, LEAD_NAME)
    assert [post.text for post in posts] == [
        f"{SECOND} messaged the holder of tasks/{task} for {LEAD} in message i-{task}" for task in tasks
    ]
    assert [len(world.cross()[f"tasks/{task}"]) for task in tasks] == [1] * 10


@pytest.mark.feature("live-master-messages-any-holder")
def test_seat_two_reaches_a_holder_of_the_front_doors_phase_and_the_owner_reads_it_in_the_channel(world: Any) -> None:
    sent = send(world, SECOND_NAME)

    [item] = inbox(world).mailbox(ENGINEER)
    assert (item.id, item.sender, item.text) == (sent["id"], SECOND_NAME, "Repair the red round")
    assert recorded(world) == [(LEAD, SECOND, SECOND_NAME, sent["id"])]
    assert posted(world) == [(SECOND, SECOND_NAME, line(SECOND, sent["id"]))]
    assert (lines(world), lines(world, SECOND)) == ([], [])
    assert world.refusals() == 0


@pytest.mark.feature("live-master-messages-any-holder")
def test_the_front_door_reaches_a_holder_of_seat_twos_phase(world: Any) -> None:
    other = "engineer@abcdef-0006"
    world.store.put_agent(SLUG, AgentRecord(other, "eng", "t2", pane_id="p-other", seat=f"eng-2@{SLUG}"))
    world.store.seats.occupy(f"eng-2@{SLUG}", other, 1)

    sent = send(world, LEAD_NAME, f"eng-2@{SLUG}")

    [row] = world.cross()["tasks/t2"]
    assert (row["owner"], row["seat"], row["by"], row["message"]) == (SECOND, LEAD, LEAD_NAME, sent["id"])
    assert lines(world, SECOND) == []
    [(seat, by, _)] = posted(world)
    assert (seat, by) == (LEAD, LEAD_NAME)


@pytest.mark.feature("live-master-messages-any-holder")
def test_the_owner_of_a_task_messages_its_holder_with_no_record_and_no_line(world: Any) -> None:
    send(world, LEAD_NAME)

    assert (recorded(world), posted(world), lines(world)) == ([], [], [])


@pytest.mark.feature("live-master-messages-any-holder")
def test_a_reply_a_say_and_a_replayed_say_reach_the_holder_and_are_recorded(world: Any) -> None:
    asked = inbox(world).send(HOLDER, SECOND, "Which spare port?")
    answer = {"op": "reply", "by": SECOND_NAME, "item": "i-reply", "args": {"id": asked.id, "text": "The spare one"}}
    inbox_cli.apply(inbox(world), answer | {"args": answer["args"] | {"fyi": False}})
    delivery.send(world.store, SLUG, "Said to you", sender=SECOND_NAME, to=HOLDER)
    said = {"args": {"slug": SLUG, "to": HOLDER, "text": "Said late", "fyi": False}, "item": "i-say"}
    delivery.apply_say(inbox(world), SECOND_NAME, said)
    delivery.apply_say(inbox(world), SECOND_NAME, said)

    got = inbox(world).mailbox(ENGINEER)
    assert [item.text for item in got] == ["The spare one", "Said to you", "Said late"]
    assert recorded(world) == [(LEAD, SECOND, SECOND_NAME, item.id) for item in got]
    assert posted(world) == [(SECOND, SECOND_NAME, line(SECOND, item.id)) for item in got]
    assert lines(world) == []
    assert [item for item in inbox(world).inbox(SECOND) if item.fyi] == []
    assert inbox(world).get(asked.id).state == "done"


@pytest.mark.feature("live-master-messages-any-holder")
def test_an_item_handed_to_the_holders_seat_is_recorded(world: Any) -> None:
    asked = inbox(world).send("engineer@abcdef-0006", SECOND, "Look at the red round")

    inbox(world).close(asked.id, SECOND_NAME, "handoff", HOLDER)

    assert [item.id for item in inbox(world).mailbox(ENGINEER)] == [asked.id]
    assert recorded(world) == [(LEAD, SECOND, SECOND_NAME, asked.id)]
    assert (posted(world), lines(world)) == ([(SECOND, SECOND_NAME, line(SECOND, asked.id))], [])


@pytest.mark.feature("live-master-messages-any-holder")
def test_a_replayed_send_is_recorded_once(world: Any) -> None:
    send(world, SECOND_NAME)

    with pytest.raises(DuplicateItem):
        send(world, SECOND_NAME)

    assert (len(recorded(world)), len(posted(world)), lines(world)) == (1, 1, [])


@pytest.mark.feature("live-master-messages-any-holder")
def test_a_reply_given_twice_is_recorded_once_and_posted_once(world: Any) -> None:
    asked = inbox(world).send(HOLDER, SECOND, "Which spare port?")
    args = {"id": asked.id, "text": "The spare one", "fyi": False}
    for item in ("i-first", "i-again"):
        inbox_cli.apply(inbox(world), {"op": "reply", "by": SECOND_NAME, "item": item, "args": args})

    assert recorded(world) == [(LEAD, SECOND, SECOND_NAME, "i-first")]
    assert (posted(world), lines(world)) == ([(SECOND, SECOND_NAME, line(SECOND, "i-first"))], [])


@pytest.mark.parametrize("bare", ["slave", "slave-2"])
@pytest.mark.feature("live-master-messages-any-holder")
def test_a_slave_writes_as_its_own_master(world: Any, bare: str) -> None:
    name = slave(world, bare)

    sent = send(world, name)

    assert [item.sender for item in inbox(world).mailbox(ENGINEER)] == [name]
    crossed = bare == "slave-2"
    assert recorded(world) == ([(LEAD, SECOND, name, sent["id"])] if crossed else [])
    assert posted(world) == ([(SECOND, name, line(SECOND, sent["id"]))] if crossed else [])
    assert lines(world) == []


@pytest.mark.feature("live-master-messages-any-holder")
def test_a_slave_whose_master_has_no_live_seat_is_refused_as_that_master(world: Any) -> None:
    third(world)
    name = slave(world, "slave-2")
    world.down(SECOND_NAME)

    with pytest.raises(InboxError, match=f"^{TASK} belongs to {LEAD}, so {SECOND} cannot message its claimant"):
        send(world, name)

    assert inbox(world).mailbox(ENGINEER) == []
    assert (recorded(world), posted(world), lines(world)) == ([], [], [])


@pytest.mark.feature("live-master-messages-any-holder")
def test_a_slave_still_messages_every_master_and_every_other_slave(world: Any) -> None:
    third(world)
    name = slave(world, "slave-2")
    slave(world, "slave")
    for number, address in enumerate((LEAD, THIRD, f"slave@{SLUG}")):
        send(world, name, address, f"i-{number}")

    assert world.cross() == {}
    assert world.refusals() == 0


@pytest.mark.feature("live-master-messages-any-holder")
def test_a_master_without_a_live_seat_is_refused(world: Any) -> None:
    third(world)
    world.down(SECOND_NAME)

    with pytest.raises(InboxError, match="cannot message its claimant"):
        send(world, SECOND_NAME)

    assert inbox(world).mailbox(ENGINEER) == []
    assert world.refusals() == 1


@pytest.mark.feature("live-master-messages-any-holder")
def test_a_master_whose_seat_a_successor_took_is_refused(world: Any) -> None:
    third(world)
    world.store.seats.occupy(SECOND, world.store.names.next(SLUG, "master"), 2)

    with pytest.raises(InboxError, match="cannot message its claimant"):
        send(world, SECOND_NAME)

    assert inbox(world).mailbox(ENGINEER) == []


@pytest.mark.feature("live-master-messages-any-holder")
def test_a_master_another_one_replaced_while_it_was_silent_is_refused(world: Any) -> None:
    seat_fence.mark(world.redis, SLUG, SECOND_NAME, 1)

    with pytest.raises(InboxError, match="went silent and another master took the front door seat"):
        send(world, SECOND_NAME)

    assert inbox(world).mailbox(ENGINEER) == []
    assert (recorded(world), posted(world), lines(world)) == ([], [], [])


@pytest.mark.feature("live-master-messages-any-holder")
def test_a_live_master_is_still_refused_at_another_masters_slave(world: Any) -> None:
    name = third(world)
    slave(world, "slave-2")

    with pytest.raises(InboxError, match=f"belongs to {SECOND}, so {THIRD} cannot message its claimant"):
        send(world, name, f"slave-2@{SLUG}")


def named_like_a_slave(world: Any, task: str, phase: str) -> str:
    """Another engineer, who holds a ledger task whose id reads like a slave seat."""
    added = {"op": "task_add", "id": f"add-{task}", "by": "swarm", "task": task, "title": task, "lane": "eng"}
    core.sync(SLUG, ops=[added | {"phase": phase}])
    name: str = world.store.names.next(SLUG, "eng")
    world.store.put_agent(SLUG, AgentRecord(name, "eng", task, pane_id="p-namesake", seat=NAMESAKE_SEAT))
    world.store.seats.occupy(NAMESAKE_SEAT, name, 1)
    return name


def owners(world: Any, task: str) -> list[tuple[str, str, str, str]]:
    return [(row["owner"], row["seat"], row["by"], row["message"]) for row in world.cross().get(f"tasks/{task}", [])]


@pytest.mark.parametrize("by_name", [True, False])
@pytest.mark.parametrize("task", ["slave-docs", "slave-2"])
@pytest.mark.feature("slave-owner-by-receiver-lane")
def test_an_engineer_task_named_like_a_slave_belongs_to_the_seat_of_its_phase(
    world: Any, task: str, by_name: bool
) -> None:
    engineer = named_like_a_slave(world, task, "p2")

    sent = send(world, LEAD_NAME, engineer if by_name else NAMESAKE_SEAT)

    assert [item.sender for item in inbox(world).mailbox(engineer)] == [LEAD_NAME]
    assert owners(world, task) == [(SECOND, LEAD, LEAD_NAME, sent["id"])]
    assert world.refusals() == 0


@pytest.mark.parametrize("by_name", [True, False])
@pytest.mark.feature("slave-owner-by-receiver-lane")
def test_a_slave_to_an_engineer_task_named_like_a_slave_is_recorded_as_its_master(world: Any, by_name: bool) -> None:
    engineer = named_like_a_slave(world, "slave-docs", "p1")
    name = slave(world, "slave-2")

    sent = send(world, name, engineer if by_name else NAMESAKE_SEAT)

    assert owners(world, "slave-docs") == [(LEAD, SECOND, name, sent["id"])]


@pytest.mark.parametrize("by_name", [True, False])
@pytest.mark.feature("slave-owner-by-receiver-lane")
def test_a_real_slave_seat_still_resolves_to_its_master(world: Any, by_name: bool) -> None:
    named_like_a_slave(world, "slave-2", "p1")
    writer, name = third(world), slave(world, "slave-2")

    with pytest.raises(InboxError, match=f"belongs to {SECOND}, so {THIRD} cannot message its claimant"):
        send(world, writer, name if by_name else f"slave-2@{SLUG}")


@pytest.mark.parametrize("down", ["ledger", "channel"])
@pytest.mark.feature("live-master-messages-any-holder")
def test_a_record_that_fails_leaves_the_message_sent_and_a_fail_open_row(
    world: Any, monkeypatch: pytest.MonkeyPatch, down: str
) -> None:
    rows: list[Any] = []

    def refused(*_given: Any) -> None:
        raise LedgerUnreachable(f"{down} down")

    def kept(slug: str, row: Any, _home: Any = None) -> None:
        rows.append((slug, row.gate, row.kind, row.agent, row.reason))

    monkeypatch.setattr(master_fence.log, "append", kept)
    if down == "ledger":
        monkeypatch.setattr(LedgerClient, "cross_message", refused)
    else:
        monkeypatch.setattr(MastersChannel, "decision", refused)

    send(world, SECOND_NAME)

    assert len(inbox(world).mailbox(ENGINEER)) == 1
    assert (len(recorded(world)), posted(world), lines(world)) == (0 if down == "ledger" else 1, [], [])
    assert rows == [(SLUG, "master-fence", "fail-open", SECOND_NAME, f"LedgerUnreachable: {down} down")]


def crossing(by: str, item: str = TASK) -> dict[str, str]:
    return {"op": "cross_message", "id": "cross-m1", "by": by, "item": item, "message": "m1"}


@pytest.mark.feature("live-master-messages-any-holder")
def test_the_ledger_refuses_the_record_of_a_seat_that_is_not_live_or_no_master(world: Any) -> None:
    for by in (cases.FORMER, ENGINEER):
        assert world.write(crossing(by)) == {
            "accepted": False,
            "warnings": [f"{TASK} belongs to {LEAD}, so {by} cannot message the holder of it"],
        }

    assert world.cross() == {}


@pytest.mark.feature("live-master-messages-any-holder")
def test_the_ledger_refuses_the_record_of_a_task_it_does_not_hold(world: Any) -> None:
    assert world.write(crossing(SECOND_NAME, "tasks/none")) == {
        "accepted": False,
        "warnings": ["cross_message on tasks/none refused: the ledger holds no such task"],
    }


@pytest.mark.parametrize(
    "changed", [{"by": "operator"}, {"by": 1}, {"item": "phases/p1"}, {"message": ""}, {"message": 1}, {"text": "x"}]
)
@pytest.mark.feature("live-master-messages-any-holder")
def test_a_malformed_record_is_rejected(changed: dict[str, Any]) -> None:
    assert core.EXTENSION_OPS["cross_message"] is ledger_crossings
    core.check_op(crossing(SECOND_NAME))

    with pytest.raises(ValueError, match="^cross_message takes id, by, item tasks/<id> and message, the message id$"):
        core.check_op(crossing(SECOND_NAME) | changed)


@pytest.mark.feature("live-master-messages-any-holder")
def test_the_client_names_the_record_after_the_message(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[Any] = []

    def call(_client: LedgerClient, slug: str, ops: list[dict[str, Any]]) -> SimpleNamespace:
        sent.append((slug, ops))
        return SimpleNamespace()

    monkeypatch.setattr(LedgerClient, "_call", call)

    LedgerClient().cross_message(SLUG, "t1", SECOND_NAME, "m1")

    assert sent == [(SLUG, [crossing(SECOND_NAME)])]


@pytest.mark.parametrize("fault", ["", "refused", "unrecorded", "unposted", "an inbox item", "a slave named itself"])
@pytest.mark.feature("live-master-messages-any-holder")
def test_the_registered_check_fails_once_a_part_of_the_rule_is_gone(
    monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    def nothing(*_given: Any) -> None:
        return None

    def told_too(store: Any, crossing: master_fence.Crossing, message: str) -> None:
        inbox_store.InboxStore(store.redis, keep_seat=True).send(crossing.by, crossing.owner, "told", fyi=True)
        ledger_client.LedgerClient().cross_message(crossing.slug, crossing.task, crossing.by, message)

    def refuse(*_given: Any) -> None:
        raise InboxError("cannot message its claimant")

    def itself(seats: master_fence.Seats, by: str) -> str:
        return seats.names.get(by, by)

    if fault == "refused":
        monkeypatch.setattr(master_fence, "check_send", refuse)
    elif fault == "unrecorded":
        monkeypatch.setattr(master_fence, "_record", nothing)
    elif fault == "unposted":
        monkeypatch.setattr(master_fence.Fence, "publish", nothing)
    elif fault == "an inbox item":
        monkeypatch.setattr(master_fence, "_record", told_too)
    elif fault:
        monkeypatch.setattr(master_fence.Seats, "writer", itself)

    assert fresh_proof._observe("master-crossing-message") is not bool(fault)


@pytest.mark.feature("slave-owner-by-receiver-lane")
def test_the_registered_check_fails_once_a_task_name_makes_an_engineer_a_slave(monkeypatch: pytest.MonkeyPatch) -> None:
    judged = master_fence.check_send

    def by_task_name(store: InboxStore, sender: str, address: str) -> master_fence.Crossing | None:
        if store.receiver_task(address).startswith("slave-"):
            raise InboxError("cannot message its claimant")
        return judged(store, sender, address)

    monkeypatch.setattr(master_fence, "check_send", by_task_name)

    assert not fresh_proof._observe("master-crossing-message")
