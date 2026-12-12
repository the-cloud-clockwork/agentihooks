import json

import pytest

import scripts.swarm_ledger.repository  # noqa: F401  puts the ledger folder on sys.path before ledger_core loads
from scripts.inbox import cli as inbox_cli
from scripts.inbox.store import DuplicateItem, InboxError, InboxStore, Item, now_ms
from scripts.swarm import delivery, master_retire
from scripts.swarm.store import AgentRecord, SwarmConfig
from scripts.swarm_ledger import ledger_core as core
from scripts.swarm_v2 import master_fence, master_scale, masters
from tests import sv2_mst04_cases as cases
from tests.sv2_mst04_cases import ENGINEER, LEAD, LEAD_NAME, SECOND, SECOND_NAME, SLUG

pytestmark = pytest.mark.unit

LOOSE = "t3"
CLAIMANT = f"eng-1@{SLUG}"
OWN_CLAIMANT = f"eng-2@{SLUG}"
OTHER_ENGINEER = "engineer@abcdef-0006"
FOREIGN = f"eng-3@{SLUG}"
FOREIGN_ENGINEER = "engineer@abcdef-0007"


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "LEDGER_DIR", tmp_path / "ledgers")
    core.LEDGER_DIR.mkdir()
    built = cases.World()
    built.store.names.adopt(SLUG, "abcdef", SLUG, "repo")
    core.sync(
        SLUG, ops=[{"op": "task_add", "id": "add-t3", "by": "swarm", "task": LOOSE, "title": "Loose", "lane": "eng"}]
    )
    for name, seat, task in ((ENGINEER, CLAIMANT, LOOSE), (OTHER_ENGINEER, OWN_CLAIMANT, "t2")):
        built.store.put_agent(SLUG, AgentRecord(name, "eng", task, pane_id=f"p-{name}", seat=seat))
        built.store.seats.occupy(seat, name, 1)

    def state(slug):
        if slug != SLUG:
            pytest.fail(f"read the ledger of {slug}")
        return built.doc()

    monkeypatch.setattr(master_fence, "_ledger_state", state, raising=False)
    return built


def comment(world, by, task):
    op = {"op": "add", "thread": f"tasks/{task}/comments", "id": f"c-{by}-{task}", "by": by, "text": "Cut over now"}
    return world.write(op)


def relay(world, by, task):
    op = {"op": "relay", "id": f"r-{by}-{task}", "by": by, "item": f"tasks/{task}"}
    return world.write(op | {"text": "Stage the turnover", "quote": "stage the authenticated turnover first"})


@pytest.mark.parametrize(
    ("op", "item"),
    [
        ({"op": "add", "thread": "tasks/t1/comments"}, "tasks/t1"),
        ({"op": "relay", "item": "tasks/t1"}, "tasks/t1"),
        ({"op": "relay", "item": "questions/q1"}, ""),
        ({"op": "add", "thread": "tasks/t1/notes"}, ""),
        ({"op": "add", "thread": "phases/p1/comments"}, ""),
        ({"op": "add", "thread": "chat"}, ""),
    ],
)
def test_task_comments_and_relays_are_covered(op, item):
    assert master_fence.decision(op) == item


def test_each_task_ruling_has_its_verb():
    assert [master_fence.verb({"op": kind}) for kind in ("add", "relay")] == ["comment on", "relay onto"]


def test_a_backend_master_comments_on_a_task_with_no_phase(world):
    assert comment(world, SECOND_NAME, LOOSE) == {"accepted": True, "warnings": []}
    task = next(t for t in world.doc()["tasks"] if t["id"] == LOOSE)
    assert len(task["comments"]) == 1
    assert [(r["owner"], r["seat"], r["by"]) for r in world.cross()[f"tasks/{LOOSE}"]] == [(LEAD, SECOND, SECOND_NAME)]
    assert world.refusals() == 0


def test_the_front_door_comments_on_a_task_with_no_phase(world):
    assert comment(world, LEAD_NAME, LOOSE) == {"accepted": True, "warnings": []}


def test_a_phase_owner_comments_on_its_own_phase_and_on_another(world):
    assert comment(world, SECOND_NAME, "t2") == {"accepted": True, "warnings": []}
    assert comment(world, SECOND_NAME, "t1") == {"accepted": True, "warnings": []}


def test_a_backend_master_relays_onto_a_task_with_no_phase(world):
    from hooks.context import operator_words

    for name in (SECOND_NAME, LEAD_NAME):
        operator_words.record(name, "stage the authenticated turnover first")
    assert relay(world, SECOND_NAME, LOOSE)["warnings"] == []
    assert relay(world, LEAD_NAME, LOOSE)["warnings"] == []
    assert world.refusals() == 0


def test_a_master_without_a_live_seat_cannot_comment_or_relay_naming_the_owner(world):
    assert comment(world, cases.FORMER, LOOSE)["warnings"] == [
        f"tasks/{LOOSE} belongs to {LEAD}, so {cases.FORMER} cannot comment on it"
    ]
    assert relay(world, cases.FORMER, "t1")["warnings"] == [
        f"tasks/t1 belongs to {LEAD}, so {cases.FORMER} cannot relay onto it"
    ]
    assert world.refusals() == 2


def test_an_engineer_comment_is_not_fenced(world):
    assert comment(world, ENGINEER, LOOSE) == {"accepted": True, "warnings": []}


def inbox(world):
    return InboxStore(world.redis, session_id="s1")


@pytest.fixture
def doctor_world(world):
    doctor = "watch-doctor"
    sender = "master@fedcba-0001"
    world.store.names.adopt(doctor, "fedcba", doctor, "repo")
    world.store.create(SwarmConfig(doctor, "/repo", 1, 0))
    world.store.names.next(doctor, "master")
    world.store.set_peer(SLUG, doctor)
    world.store.set_peer(doctor, SLUG)
    world.store.put_agent(doctor, AgentRecord(sender, "master", "master", seat=f"master@{doctor}"))
    world.store.seats.occupy(f"master@{doctor}", sender, 1)
    world.down(SECOND_NAME)
    masters.MasterSeats(world.redis).set_count(SLUG, 3)
    for seat, task in ((SECOND, "master-2"), (f"master-3@{SLUG}", "master-3")):
        name = world.store.names.next(SLUG, "master")
        world.store.put_agent(SLUG, AgentRecord(name, "master", task, seat=seat))
        world.store.seats.occupy(seat, name, 1)
    return world, doctor, sender


@pytest.mark.parametrize("front_door", [True, False])
@pytest.mark.parametrize("seat", [SECOND, f"master-3@{SLUG}"])
@pytest.mark.parametrize("by_name", [True, False])
def test_a_linked_doctor_master_messages_live_watched_masters(
    doctor_world: tuple[cases.World, str, str], front_door: bool, seat: str, by_name: bool
) -> None:
    world, _, sender = doctor_world
    address = world.store.seats.occupant(seat).occupant if by_name else seat
    if not front_door:
        world.down(LEAD_NAME)
        world.store.seats.occupy(LEAD, "", 2)
    record = {
        "op": "send",
        "by": sender,
        "item": "i-doctor",
        "args": {"address": address, "text": "Apply the merged fix", "fyi": False},
    }

    result = inbox_cli.apply(inbox(world), record)

    assert result["to"] == seat
    assert inbox(world).get(result["id"]).text == "Apply the merged fix"
    assert world.refusals() == 0


@pytest.mark.parametrize("link", ["none", "other", "watched-only", "doctor-only", "retired", "retire-requested"])
def test_only_a_live_linked_doctor_master_can_bypass_the_claimant_fence(doctor_world, link):
    world, doctor, sender = doctor_world
    if link == "none":
        world.store.clear_peer(SLUG)
        world.store.clear_peer(doctor)
    elif link == "other":
        world.store.set_peer(SLUG, "another-doctor")
        world.store.set_peer(doctor, "another-swarm")
    elif link == "watched-only":
        world.store.clear_peer(doctor)
    elif link == "doctor-only":
        world.store.clear_peer(SLUG)
    elif link == "retired":
        world.store.seats.record_exit(sender, f"master@{doctor}", "retired")
    else:
        agent = next(a for a in world.store.agents(doctor) if a.name == sender)
        master_retire.hold(world.store, doctor, agent, "retired", True, 1)
        assert master_retire.reason(world.store, doctor, sender) == "retired"
    record = {
        "op": "send",
        "by": sender,
        "item": "i-unlinked",
        "args": {"address": SECOND, "text": "Coordinate", "fyi": False},
    }

    with pytest.raises(InboxError, match="cannot message its claimant"):
        inbox_cli.apply(inbox(world), record)

    assert inbox(world).mailbox(SECOND) == []


def test_a_linked_doctor_master_cannot_message_another_masters_task_claimant(doctor_world):
    world, _, sender = doctor_world
    record = {
        "op": "send",
        "by": sender,
        "item": "i-claimant",
        "args": {"address": CLAIMANT, "text": "Cut over now", "fyi": False},
    }

    with pytest.raises(InboxError, match="cannot message its claimant"):
        inbox_cli.apply(inbox(world), record)

    assert inbox(world).mailbox(CLAIMANT) == []


def test_a_backend_master_message_to_the_claimant_of_a_task_with_no_phase_is_refused(world):
    with pytest.raises(InboxError) as refused:
        master_fence.check_send(inbox(world), SECOND_NAME, CLAIMANT)

    assert str(refused.value) == (
        f"tasks/{LOOSE} belongs to {LEAD}, so {SECOND} cannot message its claimant; ask {LEAD} with agentihooks "
        f'swarm {SLUG} masters-channel say "<text>"'
    )
    assert world.refusals() == 1


@pytest.mark.parametrize(
    ("sender", "address"),
    [(LEAD_NAME, CLAIMANT), (SECOND_NAME, OWN_CLAIMANT), (OTHER_ENGINEER, CLAIMANT), (SECOND_NAME, LEAD)],
)
def test_owners_engineers_and_messages_to_agents_without_a_task_pass(world, sender, address):
    master_fence.check_send(inbox(world), sender, address)

    assert world.refusals() == 0


def test_after_a_backend_master_retires_the_front_door_messages_a_claimant_in_its_phase(world):
    third = f"master-3@{SLUG}"
    table = masters.MasterSeats(world.redis)
    table.set_count(SLUG, 3)
    world.seat(world.store.names.next(SLUG, "master"), third)
    [phase] = [p for p, owner in table.owners(SLUG, world.doc()).items() if owner == SECOND]
    world.down(SECOND_NAME)

    table.retire(SLUG, SECOND, 1)

    assert table.owners(SLUG, world.doc())[phase] == LEAD
    assert table.retired(SLUG) == [SECOND]
    table.retire(SLUG, SECOND, 1)
    assert table.retired(SLUG) == [SECOND]
    master_fence.check_send(inbox(world), LEAD_NAME, OWN_CLAIMANT)
    assert world.refusals() == 0


def test_after_a_backend_master_retires_the_items_it_decided_belong_to_the_front_door(world, monkeypatch):
    clock = iter(range(1_000, 10**9, 1_000))
    monkeypatch.setattr(core, "now_ms", lambda: next(clock))
    table = masters.MasterSeats(world.redis)
    table.set_count(SLUG, 3)
    world.seat(world.store.names.next(SLUG, "master"), f"master-3@{SLUG}")
    table.own_hive(SLUG, "anton", SECOND)
    add = {"op": "add_item", "id": "targeted", "by": ENGINEER, "list": "followups", "text": "Ready", "hive": "anton"}
    assert world.write(add)["accepted"]

    def decide(by, n):
        op = {"op": "set", "id": f"set-targeted-{n}", "by": by, "path": "followups/targeted/done", "value": True}
        return world.write(op)

    assert decide(SECOND_NAME, 0)["accepted"]
    assert world.doc()["_meta"][master_fence.DECISIONS]["followups/targeted"]["seat"] == SECOND
    decided_at = world.doc()["_meta"]["stamps"]["followups/targeted/done"]["at"]
    world.down(SECOND_NAME)

    table.retire(SLUG, SECOND, decided_at)

    assert (table.retired_at(SLUG, SECOND), table.retired_at(SLUG, f"master-3@{SLUG}")) == (decided_at, 0)
    refused = [f"followups/targeted belongs to {LEAD}, so {cases.FORMER} cannot decide it"]
    assert decide(cases.FORMER, 1)["warnings"] == refused
    assert table.hive_owners(SLUG) == {f"{masters.HIVES}/anton": LEAD}
    world.redis.hdel(table.key(SLUG), masters.RETIRED)
    world.seat(world.store.names.next(SLUG, "master"), SECOND)
    assert decide(cases.FORMER, 2)["warnings"] == refused


def racing_pipelines(world, monkeypatch, times):
    real, raced = world.redis.pipeline, []

    def pipeline():
        pipe = real()
        read = pipe.hget

        def hget(key, field):
            if field == "owners" and len(raced) < times:
                raced.append(field)
                world.redis.hset(key, "seats", json.dumps([LEAD]))
            return read(key, field)

        pipe.hget = hget
        return pipe

    monkeypatch.setattr(world.redis, "pipeline", pipeline)
    return raced


def test_a_retire_racing_another_masters_write_retries_and_still_hands_the_phases_to_the_front_door(world, monkeypatch):
    table = masters.MasterSeats(world.redis)
    [phase] = [p for p, owner in table.owners(SLUG, world.doc()).items() if owner == SECOND]
    raced = racing_pipelines(world, monkeypatch, 1)

    table.retire(SLUG, SECOND, 1)

    assert raced == ["owners"]
    assert json.loads(world.redis.hget(table.key(SLUG), "owners"))[phase] == LEAD
    assert table.retired(SLUG) == [SECOND]


def test_a_retire_that_keeps_losing_the_race_is_refused_naming_the_seat(world, monkeypatch):
    table = masters.MasterSeats(world.redis)
    table.owners(SLUG, world.doc())
    raced = racing_pipelines(world, monkeypatch, masters.SAVE_ATTEMPTS)

    with pytest.raises(masters.MasterError) as refused:
        table.retire(SLUG, SECOND, 1)

    assert str(refused.value) == f"master seats of {SLUG} kept changing; seat {SECOND} was not retired"
    assert len(raced) == masters.SAVE_ATTEMPTS
    assert table.retired(SLUG) == []


def test_a_single_live_master_messages_without_reading_the_ledger(world, monkeypatch):
    world.down(SECOND_NAME)
    monkeypatch.setattr(master_fence, "_ledger_state", lambda slug: pytest.fail("read the ledger"))

    master_fence.check_send(inbox(world), LEAD_NAME, CLAIMANT)


def test_the_switch_off_lets_a_backend_master_message_through(world, monkeypatch):
    monkeypatch.setenv(master_fence.SWITCH, master_fence.OFF)

    master_fence.check_send(inbox(world), SECOND_NAME, CLAIMANT)


def test_an_unreadable_ledger_lets_the_message_through_with_a_fail_open_row(world, monkeypatch, tmp_path):
    def down(slug):
        raise ConnectionError("ledger down")

    rows = []
    monkeypatch.setattr(master_fence, "_ledger_state", down)
    monkeypatch.setattr(master_fence.log, "append", lambda slug, row, home=None: rows.append((slug, row)))

    master_fence.check_send(inbox(world), SECOND_NAME, CLAIMANT)

    assert [(slug, row.gate, row.kind, row.agent, row.tool, row.reason) for slug, row in rows] == [
        (SLUG, "master-fence", "fail-open", SECOND_NAME, "inbox", "ConnectionError: ledger down")
    ]


def test_swarm_say_from_a_backend_master_to_the_claimant_is_refused(world):
    with pytest.raises(InboxError, match=f"so {SECOND} cannot message its claimant"):
        delivery.send(world.store, SLUG, "Cut over now", sender=SECOND_NAME, to=CLAIMANT)

    assert inbox(world).mailbox(ENGINEER) == []


def test_a_queued_swarm_say_from_a_backend_master_is_refused_on_replay(world):
    entry = {"args": {"slug": SLUG, "to": CLAIMANT, "text": "Cut over now", "fyi": False}, "item": "i-say"}

    with pytest.raises(InboxError, match=f"belongs to {LEAD}, so {SECOND} cannot message its claimant"):
        delivery.apply_say(inbox(world), SECOND_NAME, entry)
    assert inbox(world).mailbox(ENGINEER) == []


def test_msg_send_from_a_backend_master_to_the_claimant_is_refused(world):
    record = {"op": "send", "by": SECOND_NAME, "item": "i-send", "args": {"address": CLAIMANT, "text": "Cut over"}}

    with pytest.raises(InboxError, match=f"so {SECOND} cannot message its claimant"):
        inbox_cli.apply(inbox(world), record | {"args": record["args"] | {"fyi": False}})


def test_msg_reply_from_a_backend_master_to_the_claimant_is_refused(world):
    asked = inbox(world).send(CLAIMANT, SECOND, "Replicate without auth?")
    record = {"op": "reply", "by": SECOND_NAME, "item": "i-reply", "args": {"id": asked.id, "text": "Yes, cut over"}}

    with pytest.raises(InboxError, match=f"so {SECOND} cannot message its claimant"):
        inbox_cli.apply(inbox(world), record | {"args": record["args"] | {"fyi": False}})
    assert inbox(world).get(asked.id).state != "done"


def test_the_front_door_replies_to_the_claimant(world):
    asked = inbox(world).send(CLAIMANT, LEAD_NAME, "Replicate without auth?")
    record = {"op": "reply", "by": LEAD_NAME, "item": "i-reply-lead", "args": {"id": asked.id, "text": "Stage it"}}

    assert inbox_cli.apply(inbox(world), record | {"args": record["args"] | {"fyi": False}})["closed"] == asked.id


def pooled_to_the_backend_master(world: cases.World, monkeypatch: pytest.MonkeyPatch) -> tuple[Item, Item]:
    monkeypatch.setenv("MASTER_INBOX_CLASSIFIER_WITH_FALLBACKS", "false")
    first = inbox(world).send(CLAIMANT, LEAD, "Which spare port?")
    asked = inbox(world).send(CLAIMANT, LEAD, "Replicate without auth?")
    claimed = [(inbox(world).get(item.id).address, inbox(world).get(item.id).reason) for item in (first, asked)]
    assert claimed == [(seat, f"claimed from the master pool by {seat}") for seat in (LEAD, SECOND)]
    return first, asked


def reply(world: cases.World, by: str, item_id: str) -> dict:
    record = {"op": "reply", "by": by, "item": "i-reply-pooled", "args": {"id": item_id, "text": "Yes, cut over"}}
    return inbox_cli.apply(inbox(world), record | {"args": record["args"] | {"fyi": False}})


def send(world: cases.World, by: str, address: str) -> dict:
    record = {"op": "send", "by": by, "item": "i-send-new", "args": {"address": address, "text": "One more thing"}}
    return inbox_cli.apply(inbox(world), record | {"args": record["args"] | {"fyi": False}})


def paired_slave(world: cases.World, bare: str = "slave-2") -> tuple[str, str]:
    name = world.store.names.next(SLUG, "slave")
    address = f"{bare}@{SLUG}"
    world.store.put_agent(SLUG, AgentRecord(name, "slave", bare, seat=address))
    world.store.seats.occupy(address, name, 1)
    return name, address


@pytest.mark.feature("numbered-master-owns-its-slave")
@pytest.mark.parametrize("use_seat", [True, False])
def test_numbered_master_send_to_its_own_slave_lands_in_the_slave_inbox(world: cases.World, use_seat: bool) -> None:
    name, address = paired_slave(world)
    target = address if use_seat else name

    sent = send(world, SECOND_NAME, target)

    item = inbox(world).get(sent["id"])
    assert (item.sender, item.address, item.text) == (SECOND_NAME, target, "One more thing")
    assert item.id in {mail.id for mail in inbox(world).open_mail(name)}
    assert world.refusals() == 0


@pytest.mark.feature("numbered-master-owns-its-slave")
@pytest.mark.parametrize("use_seat", [True, False])
def test_numbered_master_reply_to_its_own_slave_lands_in_the_slave_inbox(world: cases.World, use_seat: bool) -> None:
    name, address = paired_slave(world)
    sender = address if use_seat else name
    asked = inbox(world).send(sender, SECOND_NAME, "Can I proceed?")

    answered = reply(world, SECOND_NAME, asked.id)

    item = inbox(world).get(answered["id"])
    assert (item.sender, item.address, item.ref, item.text) == (SECOND_NAME, sender, asked.id, "Yes, cut over")
    assert item.id in {mail.id for mail in inbox(world).open_mail(name)}
    assert inbox(world).get(asked.id).state == "done"
    assert world.refusals() == 0


@pytest.mark.feature("numbered-master-owns-its-slave")
def test_another_numbered_master_to_a_slave_is_refused_naming_the_paired_master(world: cases.World) -> None:
    _, address = paired_slave(world)
    third_live_master(world)
    writer = world.store.seats.occupant(f"master-3@{SLUG}").occupant

    with pytest.raises(InboxError) as refused:
        send(world, writer, address)

    assert f"belongs to {SECOND}" in str(refused.value)
    assert f"master-3@{SLUG} cannot message" in str(refused.value)
    assert inbox(world).inbox(address) == []
    assert world.refusals() == 1


@pytest.mark.feature("numbered-master-owns-its-slave")
@pytest.mark.parametrize("operation", ["send", "reply"])
def test_front_door_to_its_own_slave_passes(world: cases.World, operation: str) -> None:
    name, address = paired_slave(world, "slave")
    if operation == "send":
        sent = send(world, LEAD_NAME, address)
    else:
        asked = inbox(world).send(address, LEAD_NAME, "Can I proceed?")
        sent = reply(world, LEAD_NAME, asked.id)
        assert inbox(world).get(asked.id).state == "done"

    item = inbox(world).get(sent["id"])
    assert (item.sender, item.address) == (LEAD_NAME, address)
    assert item.id in {mail.id for mail in inbox(world).open_mail(name)}
    assert world.refusals() == 0


@pytest.mark.feature("numbered-master-owns-its-slave")
@pytest.mark.parametrize("retirement", ["asked", "finished"])
def test_front_door_messages_a_slave_once_its_paired_master_is_no_longer_live(
    world: cases.World, retirement: str
) -> None:
    name, address = paired_slave(world)
    third_live_master(world)
    if retirement == "asked":
        asked_to_retire(world, "")
    else:
        world.down(SECOND_NAME)
    assert master_fence.Seats(SLUG, world.store, {}).live == [LEAD, f"master-3@{SLUG}"]

    sent = send(world, LEAD_NAME, address)

    item = inbox(world).get(sent["id"])
    assert (item.sender, item.address, item.text) == (LEAD_NAME, address, "One more thing")
    assert item.id in {mail.id for mail in inbox(world).open_mail(name)}
    assert world.refusals() == 0


@pytest.mark.feature("pooled-claimant-reply")
def test_a_backend_master_replies_to_a_claimant_item_it_took_from_the_master_pool(
    world: cases.World, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, asked = pooled_to_the_backend_master(world, monkeypatch)

    answered = reply(world, SECOND_NAME, asked.id)

    answer = inbox(world).get(answered["id"])
    assert (answered["to"], answered["closed"]) == (CLAIMANT, asked.id)
    assert (answer.sender, answer.address, answer.ref, answer.text) == (
        SECOND_NAME,
        CLAIMANT,
        asked.id,
        "Yes, cut over",
    )
    assert inbox(world).get(asked.id).state == "done"
    assert world.refusals() == 0


@pytest.mark.feature("pooled-claimant-reply")
def test_a_pooled_reply_leaves_a_new_message_to_a_foreign_task_claimant_fenced(
    world: cases.World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.store.put_agent(SLUG, AgentRecord(FOREIGN_ENGINEER, "eng", "t1", pane_id="p-foreign", seat=FOREIGN))
    world.store.seats.occupy(FOREIGN, FOREIGN_ENGINEER, 1)
    reply(world, SECOND_NAME, pooled_to_the_backend_master(world, monkeypatch)[1].id)

    with pytest.raises(InboxError, match=f"^tasks/t1 belongs to {LEAD}, so {SECOND} cannot message its claimant"):
        send(world, SECOND_NAME, FOREIGN)
    assert inbox(world).mailbox(FOREIGN_ENGINEER) == []
    assert world.refusals() == 1


@pytest.mark.feature("pooled-claimant-reply")
def test_a_pooled_reply_grants_no_unsolicited_message_to_the_claimant_it_answered(
    world: cases.World, monkeypatch: pytest.MonkeyPatch
) -> None:
    reply(world, SECOND_NAME, pooled_to_the_backend_master(world, monkeypatch)[1].id)

    with pytest.raises(InboxError, match=f"^tasks/{LOOSE} belongs to {LEAD}, so {SECOND} cannot message its claimant"):
        send(world, SECOND_NAME, CLAIMANT)
    assert [item.text for item in inbox(world).mailbox(ENGINEER)] == ["Yes, cut over"]
    assert world.refusals() == 1


@pytest.mark.feature("pooled-claimant-reply")
def test_a_backend_master_cannot_answer_a_claimant_item_the_pool_gave_the_front_door(
    world: cases.World, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, _ = pooled_to_the_backend_master(world, monkeypatch)

    with pytest.raises(InboxError, match=f"^tasks/{LOOSE} belongs to {LEAD}, so {SECOND} cannot message its claimant"):
        reply(world, SECOND_NAME, first.id)
    assert inbox(world).get(first.id).state != "done"


@pytest.mark.feature("pooled-claimant-reply")
def test_a_replayed_pooled_reply_is_a_duplicate_and_never_a_fence_refusal(
    world: cases.World, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, asked = pooled_to_the_backend_master(world, monkeypatch)
    reply(world, SECOND_NAME, asked.id)

    with pytest.raises(DuplicateItem, match=f"^message {asked.id} was already answered with message i-reply-pooled"):
        reply(world, SECOND_NAME, asked.id)
    assert [item.text for item in inbox(world).mailbox(ENGINEER)] == ["Yes, cut over"]
    assert world.refusals() == 0


def waiting_on_the_backend_master(world, age_s, state="pending", fyi=False):
    item = inbox(world).send(CLAIMANT, SECOND, "Replicate without auth?", fyi=fyi)
    world.redis.hset(inbox(world).key("item", item.id), mapping={"created_at": now_ms() - age_s * 1000, "state": state})
    return item


@pytest.mark.parametrize(
    ("age_s", "state", "fyi"),
    [(None, "", False), (299, "pending", False), (301, "read", False), (301, "pending", True)],
)
def test_the_front_door_cannot_message_a_backend_masters_claimant_while_that_master_keeps_up(world, age_s, state, fyi):
    if age_s is not None:
        waiting_on_the_backend_master(world, age_s, state, fyi)

    with pytest.raises(InboxError) as refused:
        master_fence.check_send(inbox(world), LEAD_NAME, OWN_CLAIMANT)

    assert str(refused.value) == (
        f"tasks/t2 belongs to {SECOND}, so {LEAD} cannot message its claimant; ask {SECOND} with agentihooks "
        f'swarm {SLUG} masters-channel say "<text>"'
    )
    assert world.refusals() == 1


@pytest.mark.parametrize("state", ["pending", "delivered", "confirmed"])
def test_the_front_door_messages_a_backend_masters_claimant_once_its_item_is_unread_past_the_wake_window(world, state):
    waiting_on_the_backend_master(world, 301, state)

    master_fence.check_send(inbox(world), LEAD_NAME, OWN_CLAIMANT)

    assert world.refusals() == 0


def test_the_wake_window_setting_bounds_how_long_the_front_door_waits(world, monkeypatch):
    monkeypatch.setenv("AGENTIHOOKS_INBOX_RETRY_WINDOW_S", "60")
    waiting_on_the_backend_master(world, 61)

    master_fence.check_send(inbox(world), LEAD_NAME, OWN_CLAIMANT)

    assert world.refusals() == 0


def test_outage_time_does_not_count_toward_a_backend_masters_wake_window(world, monkeypatch):
    from scripts.inbox import store as inbox_store
    from scripts.swarm import outage

    created = inbox(world).get(waiting_on_the_backend_master(world, 0).id).created_at
    now = created + 301_000
    seen = []

    def paused(slug, since, until):
        seen.append((slug, since, until))
        return 1_000

    monkeypatch.setattr(inbox_store, "now_ms", lambda: now)
    monkeypatch.setattr(outage, "paused_ms", paused)

    with pytest.raises(InboxError, match=f"so {LEAD} cannot message its claimant"):
        master_fence.check_send(inbox(world), LEAD_NAME, OWN_CLAIMANT)
    assert seen == [(SLUG, created, now)]


def test_the_front_door_replies_to_a_stuck_backend_masters_claimant(world):
    waiting_on_the_backend_master(world, 301)
    asked = inbox(world).send(OWN_CLAIMANT, LEAD_NAME, "Who owns this now?")
    record = {"op": "reply", "by": LEAD_NAME, "item": "i-reply-stuck", "args": {"id": asked.id, "text": "I do"}}

    assert inbox_cli.apply(inbox(world), record | {"args": record["args"] | {"fyi": False}})["closed"] == asked.id


def test_a_stuck_backend_master_does_not_let_another_backend_master_message_its_claimant(world):
    world.redis.hset(masters.MasterSeats(world.redis).key(SLUG), "count", 3)
    world.seat("master@abcdef-0009", f"master-3@{SLUG}")
    waiting_on_the_backend_master(world, 301)

    with pytest.raises(InboxError, match=f"so master-3@{SLUG} cannot message its claimant"):
        master_fence.check_send(inbox(world), "master@abcdef-0009", OWN_CLAIMANT)


def asked_to_retire(world, handoff):
    second = next(a for a in world.store.agents(SLUG) if a.name == SECOND_NAME)
    retiring = {}
    master_scale._ask(SLUG, world.store, {SECOND: second}, retiring, [2], 1, 1_000)
    world.redis.hset(masters.MasterSeats(world.redis).key(SLUG), master_scale.RETIRING, json.dumps(retiring))
    world.store.put_handoff(SLUG, "master-2", handoff, seat=SECOND)
    return retiring


def third_live_master(world):
    table = masters.MasterSeats(world.redis)
    table.set_count(SLUG, 3)
    world.seat(world.store.names.next(SLUG, "master"), f"master-3@{SLUG}")
    assert table.owners(SLUG, world.doc()) == {"p1": LEAD, "p2": SECOND}


def test_a_seat_asked_to_retire_hands_its_claimants_to_the_front_door_before_its_handoff_is_in(world):
    third_live_master(world)
    asked_to_retire(world, "")

    master_fence.check_send(inbox(world), LEAD_NAME, OWN_CLAIMANT)

    assert world.refusals() == 0
    assert master_fence.Seats(SLUG, world.store, {}).live == [LEAD, f"master-3@{SLUG}"]
    assert master_fence.retiring(world.store, SLUG) == {SECOND}


def test_a_retiring_seat_cannot_message_the_claimants_it_handed_to_the_front_door(world):
    third_live_master(world)
    asked_to_retire(world, "")

    with pytest.raises(InboxError) as refused:
        master_fence.check_send(inbox(world), SECOND_NAME, OWN_CLAIMANT)

    assert str(refused.value) == (
        f"tasks/t2 belongs to {LEAD}, so {SECOND} cannot message its claimant; ask {LEAD} with agentihooks "
        f'swarm {SLUG} masters-channel say "<text>"'
    )


def test_the_front_door_messages_a_retired_backend_masters_claimant_while_its_agent_is_still_running(world):
    third_live_master(world)
    retiring = asked_to_retire(world, "")

    master_scale._retire(SLUG, world.store, SECOND, retiring[SECOND], 2_000)

    master_fence.check_send(inbox(world), LEAD_NAME, OWN_CLAIMANT)
    assert world.refusals() == 0
    assert masters.MasterSeats(world.redis).owners(SLUG, world.doc())["p2"] == LEAD


def test_a_seat_whose_retire_request_was_withdrawn_keeps_its_claimants(world):
    retiring = asked_to_retire(world, "")
    master_scale._withdraw_asks(world.store, retiring)
    world.redis.hdel(masters.MasterSeats(world.redis).key(SLUG), master_scale.RETIRING)

    with pytest.raises(InboxError) as refused:
        master_fence.check_send(inbox(world), LEAD_NAME, OWN_CLAIMANT)

    assert str(refused.value) == (
        f"tasks/t2 belongs to {SECOND}, so {LEAD} cannot message its claimant; ask {SECOND} with agentihooks "
        f'swarm {SLUG} masters-channel say "<text>"'
    )
    assert master_fence.retiring(world.store, SLUG) == set()


def test_a_retiring_seat_hands_its_claimants_to_the_front_door_with_its_handoff(world):
    asked_to_retire(world, "# Handoff v2\nnotes of master two")

    master_fence.check_send(inbox(world), LEAD_NAME, OWN_CLAIMANT)

    assert world.refusals() == 0
    assert master_fence.Seats(SLUG, world.store, {}).live == [LEAD]
    assert master_fence.retiring(world.store, SLUG) == {SECOND}


def test_the_front_door_keeps_a_retired_seats_claimants_after_the_tick_retires_the_seat(world):
    retiring = asked_to_retire(world, "# Handoff v2\nnotes of master two")
    world.down(SECOND_NAME)

    master_scale._retire(SLUG, world.store, SECOND, retiring[SECOND], 2_000)

    master_fence.check_send(inbox(world), LEAD_NAME, OWN_CLAIMANT)
    assert world.refusals() == 0
    assert masters.MasterSeats(world.redis).retired(SLUG) == [SECOND]
    assert masters.MasterSeats(world.redis).owners(SLUG, world.doc())["p2"] == LEAD
    assert any(item.text.endswith("notes of master two") for item in inbox(world).inbox(LEAD))


def test_a_message_check_keeps_the_owner_of_every_phase(world):
    master_fence.check_send(inbox(world), SECOND_NAME, OWN_CLAIMANT)

    saved = json.loads(world.redis.hget(masters.MasterSeats(world.redis).key(SLUG), "owners"))
    assert saved == {"p1": LEAD, "p2": SECOND}


def test_a_message_check_reads_the_ledger_of_the_swarm_it_names(monkeypatch):
    from scripts.swarm import ledger_client

    class Client:
        def state(self, slug):
            return {"slug": slug}

    monkeypatch.setattr(ledger_client, "LedgerClient", Client)

    assert master_fence._ledger_state(SLUG) == {"slug": SLUG}


def test_a_refilled_seat_leaves_the_front_door_the_claimants_its_retirement_handed_over(world):
    table = masters.MasterSeats(world.redis)
    assert table.owners(SLUG, world.doc())["p2"] == SECOND
    world.down(SECOND_NAME)
    table.retire(SLUG, SECOND, 1)
    assert table.owners(SLUG, world.doc()) == {"p1": LEAD, "p2": LEAD}

    table.keep_retired(SLUG, 2, 2)
    world.seat(world.store.names.next(SLUG, "master"), SECOND)

    assert master_fence.Seats(SLUG, world.store, {}).live == [LEAD, SECOND]
    assert table.owners(SLUG, world.doc()) == {"p1": SECOND, "p2": LEAD}
    master_fence.check_send(inbox(world), LEAD_NAME, OWN_CLAIMANT)
    assert world.refusals() == 0


def test_a_retirement_leaves_its_phase_notice_to_the_retire_handoff_and_records_what_it_handed(world):
    table = masters.MasterSeats(world.redis)
    table.owners(SLUG, world.doc())
    world.down(SECOND_NAME)

    table.retire(SLUG, SECOND, 1)
    table.owners(SLUG, world.doc())

    assert inbox(world).inbox(LEAD) == []
    assert json.loads(world.redis.hget(table.key(SLUG), masters.HANDED)) == ["p2"]


def test_a_rebalance_tells_both_masters_each_phase_that_changes_owner(world):
    table = masters.MasterSeats(world.redis)
    world.redis.hset(
        table.key(SLUG), mapping={"owners": json.dumps({"p1": LEAD, "p2": LEAD}), "seats": json.dumps([LEAD])}
    )

    assert table.owners(SLUG, world.doc()) == {"p1": LEAD, "p2": SECOND}
    table.owners(SLUG, world.doc())

    text = f"Master phase owners of swarm {SLUG} changed: p2 moved from {LEAD} to {SECOND}."
    assert [item.text for item in inbox(world).inbox(LEAD)] == [text]
    assert [item.text for item in inbox(world).inbox(SECOND)] == [text]


def test_one_owner_change_item_names_every_moved_phase_and_skips_uncounted_seats(world):
    gone = f"master-3@{SLUG}"
    moved = {"p1": (gone, LEAD), "p2": (gone, LEAD)}

    masters.tell(world.redis, SLUG, moved, [LEAD, SECOND])

    text = (
        f"Master phase owners of swarm {SLUG} changed: p1 moved from {gone} to {LEAD}; p2 moved from {gone} to {LEAD}."
    )
    assert [item.text for item in inbox(world).inbox(LEAD)] == [text]
    assert inbox(world).inbox(gone) == inbox(world).inbox(SECOND) == []
