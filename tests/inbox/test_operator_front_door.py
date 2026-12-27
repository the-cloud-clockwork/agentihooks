import pytest

from scripts.inbox import channel, cli, exits, outbox
from scripts.inbox.store import InboxError, InboxStore
from scripts.swarm.store import MASTER, AgentRecord, RedisStore, SwarmConfig
from scripts.swarm_v2 import stand_in

pytestmark = pytest.mark.unit

SLUG = "sw"
DOOR = f"master@{SLUG}"
ENG = AgentRecord("sw-eng-1", "eng", "t1", pane_id="p1", seat=f"eng-1@{SLUG}")
BOSS = AgentRecord("sw-master-1", MASTER, MASTER, pane_id="pm", seat=DOOR)
SPARE = AgentRecord("sw-master-2", MASTER, MASTER, pane_id="pm2", seat=f"master-2@{SLUG}")


@pytest.fixture
def inbox(monkeypatch):
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    store.create(SwarmConfig(SLUG, "/repo", 1, 1))
    for agent in (ENG, BOSS, SPARE):
        store.put_agent(SLUG, agent)
        store.seats.occupy(agent.seat, agent.name, 1)
    box = InboxStore(store.redis)
    monkeypatch.setattr(cli, "connect", lambda: box)
    monkeypatch.setattr(cli, "registered_name", lambda: "")
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    return box


def run_as(monkeypatch, agent, *argv):
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", agent.name)
    return cli.main(list(argv))


@pytest.mark.feature("inbox-operator-front-door")
def test_a_lane_agent_send_to_the_operator_goes_to_its_front_door(inbox, monkeypatch):
    assert run_as(monkeypatch, ENG, "send", "operator", "the pull request is in the merge queue") == 0
    assert inbox.inbox("operator") == []
    [item] = inbox.open_mail(DOOR)
    assert (item.sender, item.text) == (ENG.name, "the pull request is in the merge queue")


def test_a_second_master_send_to_the_operator_goes_to_the_front_door(inbox, monkeypatch):
    assert run_as(monkeypatch, SPARE, "send", "operator", "the phase is planned") == 0
    assert inbox.inbox("operator") == []
    assert [item.sender for item in inbox.open_mail(DOOR)] == [SPARE.name]


@pytest.mark.feature("inbox-operator-front-door")
def test_the_front_door_never_writes_to_the_operator_first(inbox, monkeypatch, capsys):
    assert run_as(monkeypatch, BOSS, "send", "operator", "the phase is planned") == 1
    assert "first" in capsys.readouterr().err and inbox.inbox("operator") == []


@pytest.mark.feature("inbox-operator-front-door")
def test_a_session_outside_any_swarm_never_writes_to_the_operator_first(inbox, monkeypatch, capsys):
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", "alice")
    assert cli.main(["send", "operator", "the build is green"]) == 1
    assert "first" in capsys.readouterr().err and inbox.inbox("operator") == []


def test_an_unseated_master_answers_the_operator_through_the_front_door(inbox):
    asked = inbox.send("operator", "sw-master-3", "status")
    answer = inbox.reply(asked.id, "sw-master-3", "two tasks left")
    assert answer.address == DOOR and inbox.inbox("operator") == []


def test_a_lane_agent_reply_to_an_operator_item_goes_to_its_front_door_with_his_item(inbox, monkeypatch):
    asked = inbox.send("operator", ENG.name, "is the fix merged")
    assert run_as(monkeypatch, ENG, "reply", asked.id, "handed", "off", "to", "my", "seat") == 0
    assert inbox.inbox("operator") == []
    held = {item.id: item for item in inbox.open_mail(DOOR)}
    assert asked.id in held and held[asked.id].sender == "operator"
    [answer] = [item for item in held.values() if item.sender == ENG.name]
    assert (answer.text, answer.ref) == ("handed off to my seat", asked.id)


def test_a_lane_agent_channel_reply_to_an_operator_item_goes_to_its_front_door(inbox):
    asked = inbox.send("operator", ENG.name, "is the fix merged")
    assert channel.answer(inbox, ENG.name, asked.id, "merged").startswith(f"sent to {DOOR}")
    assert inbox.inbox("operator") == []


def test_the_front_door_reply_to_an_operator_item_still_posts(inbox, monkeypatch):
    asked = inbox.send("operator", BOSS.name, "status")
    assert run_as(monkeypatch, BOSS, "reply", asked.id, "two", "tasks", "left") == 0
    [answer] = inbox.inbox("operator")
    assert (answer.sender, answer.text, answer.ref) == (BOSS.name, "two tasks left", asked.id)
    assert inbox.get(asked.id).state == "done"


def test_a_close_notice_for_an_operator_item_goes_to_the_front_door(inbox):
    asked = inbox.send("operator", ENG.name, "is the fix merged")
    exits.settle(inbox, ENG.name, "", "finished its task and exited")
    assert inbox.get(asked.id).state == "cancelled"
    assert inbox.inbox("operator") == []
    assert any(asked.id in item.text and item.sender == exits.BY for item in inbox.open_mail(DOOR))


def test_a_close_notice_for_a_minted_agent_operator_item_names_the_agent_at_the_front_door(inbox):
    swarm = RedisStore(inbox.redis)
    name = swarm.next_name(SLUG, "eng")
    swarm.put_agent(SLUG, AgentRecord(name, "eng", "t2", pane_id="p2", seat=f"eng-2@{SLUG}"))
    swarm.seats.occupy(f"eng-2@{SLUG}", name, 1)
    asked = inbox.send("operator", name, "is the fix merged")
    exits.settle(inbox, name, "", "finished its task and exited")
    assert inbox.inbox("operator") == []
    notices = [item.text for item in inbox.open_mail(DOOR) if item.sender == exits.BY]
    assert notices == [exits._told(asked, name, "finished its task and exited")]


def test_a_referred_answer_keeps_its_id_flag_and_replier(inbox):
    asked = inbox.send("operator", ENG.name, "is the fix merged")
    answer = inbox.reply(asked.id, ENG.name, "merged", fyi=True, answer_id="a1")
    assert (answer.id, answer.fyi, answer.address) == ("a1", True, DOOR)
    last = inbox.history(asked.id)[-1]
    assert (last["by"], last["reason"]) == (ENG.name, f"handed to {DOOR}: only the front door answers the operator")


def test_a_referred_answer_retry_returns_the_first_answer(inbox):
    asked = inbox.send("operator", ENG.name, "is the fix merged")
    inbox.send(ENG.name, DOOR, "merged", ref=asked.id, item_id="a1")
    answer = inbox.reply(asked.id, ENG.name, "merged", answer_id="a1")
    assert (answer.id, answer.text, answer.ref) == ("a1", "merged", asked.id)


def test_a_lane_agent_reply_to_a_closed_operator_item_is_refused(inbox):
    asked = inbox.send("operator", ENG.name, "is the fix merged")
    inbox.close(asked.id, ENG.name, "cancel")
    with pytest.raises(InboxError, match=f"message {asked.id} is closed"):
        inbox.reply(asked.id, ENG.name, "merged")


SECOND_SEAT, THIRD_SEAT = f"master-2@{SLUG}", f"master-3@{SLUG}"
THIRD = AgentRecord("sw-master-3", MASTER, MASTER, pane_id="pm3", seat=THIRD_SEAT)


@pytest.fixture
def stood_in(inbox: InboxStore) -> InboxStore:
    """The inbox of a swarm whose second master stands in for the front door, with a third master beside it."""
    store = RedisStore(inbox.redis)
    store.put_agent(SLUG, THIRD)
    store.seats.occupy(THIRD_SEAT, THIRD.name, 1)
    to_second = stand_in.Candidate(SECOND_SEAT, "spare")
    assert stand_in.open_record(inbox.redis, SLUG, 0, to_second, "root", "root is silent", 1)
    return inbox


@pytest.mark.feature("stand-in-operator-answers")
def test_the_acting_seat_reply_to_an_operator_item_posts(stood_in: InboxStore, monkeypatch: pytest.MonkeyPatch) -> None:
    asked = stood_in.send("operator", SECOND_SEAT, "status")
    assert run_as(monkeypatch, SPARE, "reply", asked.id, "two", "tasks", "left") == 0
    [answer] = stood_in.inbox("operator")
    assert (answer.sender, answer.text, answer.ref) == (SPARE.name, "two tasks left", asked.id)
    assert stood_in.get(asked.id).state == "done"


@pytest.mark.feature("stand-in-operator-answers")
@pytest.mark.parametrize("agent", [BOSS, THIRD, ENG], ids=lambda agent: agent.name)
def test_any_other_answer_to_an_operator_item_goes_to_the_acting_seat_with_his_item(
    stood_in: InboxStore, agent: AgentRecord
) -> None:
    asked = stood_in.send("operator", agent.name, "is the fix merged")
    answer = stood_in.reply(asked.id, agent.name, "merged")
    assert (answer.address, answer.ref) == (SECOND_SEAT, asked.id)
    assert stood_in.get(asked.id).address == SECOND_SEAT
    assert stood_in.inbox("operator") == []


@pytest.mark.feature("stand-in-operator-answers")
@pytest.mark.parametrize("agent", [SPARE, BOSS], ids=["acting", "old-front-door"])
def test_a_first_write_to_the_operator_is_refused_to_the_acting_seat_and_handed_to_it_from_the_old_front_door(
    stood_in: InboxStore, monkeypatch: pytest.MonkeyPatch, agent: AgentRecord
) -> None:
    refused = run_as(monkeypatch, agent, "send", "operator", "the phase is planned")
    referred = [item.sender for item in stood_in.open_mail(SECOND_SEAT)]
    assert (refused, referred) == ((1, []) if agent is SPARE else (0, [BOSS.name]))
    assert stood_in.inbox("operator") == []


@pytest.mark.feature("stand-in-operator-answers")
@pytest.mark.parametrize("moved", [False, True], ids=["item-still-at-the-front-door", "item-already-moved"])
def test_a_queued_answer_of_the_old_front_door_is_referred_at_replay(inbox: InboxStore, moved: bool) -> None:
    asked = inbox.send("operator", DOOR, "status")
    outbox.append(outbox.record("reply", BOSS.name, {"id": asked.id, "text": "two tasks left", "fyi": False}, "a1"))
    to_second = stand_in.Candidate(SECOND_SEAT, "spare")
    assert stand_in.open_record(inbox.redis, SLUG, 0, to_second, "root", "root is silent", 1)
    if moved:
        inbox.redirect(asked.id, "swarm", SECOND_SEAT, "the acting seat takes it")
        inbox.deliver(asked.id, SPARE.name)
    assert outbox.flush(inbox).applied == ["a1"]
    answer = inbox.get("a1")
    assert (answer.address, answer.ref, answer.text) == (SECOND_SEAT, asked.id, "two tasks left")
    assert inbox.reply(asked.id, BOSS.name, "two tasks left", answer_id="a1") == answer
    held = inbox.get(asked.id)
    assert (held.address, held.state) == (SECOND_SEAT, "delivered" if moved else "pending")
    assert inbox.inbox("operator") == []


@pytest.mark.feature("stand-in-operator-answers")
@pytest.mark.parametrize("agent", [THIRD, ENG], ids=lambda agent: agent.name)
def test_only_the_old_front_door_answers_an_item_that_moved_away_from_it(
    stood_in: InboxStore, agent: AgentRecord
) -> None:
    asked = stood_in.send("operator", SECOND_SEAT, "status")
    with pytest.raises(InboxError, match=f"message {asked.id} belongs to {SECOND_SEAT}"):
        stood_in.reply(asked.id, agent.name, "two tasks left")


@pytest.mark.feature("stand-in-operator-answers")
def test_the_front_door_answers_the_operator_again_after_the_close(stood_in: InboxStore) -> None:
    assert stand_in.close_record(stood_in.redis, SLUG, 1, 2)
    mine, theirs = (stood_in.send("operator", seat, "status") for seat in (DOOR, SECOND_SEAT))
    assert stood_in.reply(mine.id, BOSS.name, "two tasks left").address == "operator"
    assert stood_in.reply(theirs.id, SPARE.name, "two tasks left").address == DOOR
