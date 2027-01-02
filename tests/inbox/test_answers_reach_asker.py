"""An answer to a message a master sent itself reaches that master while its slave is live."""

import json

import pytest

from scripts.inbox.store import InboxStore, Item
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from scripts.swarm_v2 import stand_in

pytestmark = pytest.mark.unit

SLUG = "sw"
FRONT = "master@sw"
SECOND = "master-2@sw"
SLAVE = "slave@sw"
SECOND_SLAVE = "slave-2@sw"
MASTER_ONE = "master@abcdef-0001"
MASTER_TWO = "master@abcdef-0002"
SLAVE_ONE = "slave@abcdef-0003"
NEXT = "master@abcdef-0005"
WORKER = "engineer@abcdef-0006"


def _seat(store: RedisStore, seat: str, name: str, lane: str, state: str = "working", at: int = 1) -> None:
    store.put_agent(SLUG, AgentRecord(name, lane, lane, seat=seat, state=state))
    store.seats.occupy(seat, name, at=at)


@pytest.fixture
def swarm() -> RedisStore:
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    store.create(SwarmConfig(SLUG, "/repo", max_eng=1, max_ci=1))
    _seat(store, FRONT, MASTER_ONE, "master")
    _seat(store, SECOND, MASTER_TWO, "master")
    _seat(store, SLAVE, SLAVE_ONE, "slave")
    _seat(store, SECOND_SLAVE, "slave@abcdef-0004", "slave")
    return store


@pytest.fixture
def inbox(swarm: RedisStore) -> InboxStore:
    return InboxStore(swarm.redis, session_id="s1")


def _held(inbox: InboxStore, item: Item) -> list[str]:
    """Every seat and session that holds the item as pending mail."""
    places = (FRONT, SECOND, SLAVE, SECOND_SLAVE, MASTER_ONE, MASTER_TWO, NEXT)
    return [place for place in places if item.id in {row.id for row in inbox.pending_items(place)}]


@pytest.mark.feature("master-answer-reaches-asker")
@pytest.mark.parametrize(
    ("asker", "seat"), [(MASTER_ONE, FRONT), (MASTER_TWO, SECOND), (FRONT, FRONT), (SECOND, SECOND)]
)
def test_an_answer_reaches_the_master_that_asked_once(inbox: InboxStore, asker: str, seat: str) -> None:
    asked = inbox.send(asker, WORKER, "which one is it")
    answer = inbox.reply(asked.id, WORKER, "the first")
    assert (answer.address, answer.ref, answer.sender) == (seat, asked.id, WORKER)
    assert _held(inbox, answer) == [seat]
    assert inbox.reply(asked.id, WORKER, "the first").id == answer.id
    assert _held(inbox, answer) == [seat]
    assert inbox.get(asked.id).state == "done"


@pytest.mark.feature("master-answer-reaches-asker")
def test_an_answer_reaches_the_master_that_took_the_seat_since(swarm: RedisStore, inbox: InboxStore) -> None:
    asked = inbox.send(MASTER_ONE, WORKER, "which one is it")
    swarm.put_agent(SLUG, AgentRecord(MASTER_ONE, "master", "master", seat=FRONT, state="finished"))
    _seat(swarm, FRONT, NEXT, "master", at=2)
    answer = inbox.reply(asked.id, WORKER, "the first")
    assert answer.address == FRONT
    assert answer.id in {row.id for row in inbox.pending_mail(NEXT)}


@pytest.mark.feature("master-answer-reaches-asker")
@pytest.mark.parametrize("target", [MASTER_ONE, FRONT])
def test_a_handoff_to_the_master_by_name_or_seat_delivers(
    inbox: InboxStore, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], target: str
) -> None:
    from scripts.inbox import cli

    monkeypatch.setattr(cli, "connect", lambda: inbox)
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", SLAVE_ONE)
    item = inbox.send(WORKER, FRONT, "a report")
    assert item.address == SLAVE
    assert cli.main(["close", item.id, "handoff", target, "yours"]) == 0
    reason = f"handed off to {target} yours"
    assert json.loads(capsys.readouterr().out) == {"id": item.id, "state": "pending", "reason": reason}
    assert _held(inbox, item) == [FRONT]
    assert [entry.get("state") for entry in inbox.history(item.id)].count("pending") == 2


@pytest.mark.feature("master-answer-reaches-asker")
def test_a_handoff_to_a_replaced_master_delivers_to_the_one_on_its_seat(swarm: RedisStore, inbox: InboxStore) -> None:
    item = inbox.send(WORKER, FRONT, "a report")
    _seat(swarm, FRONT, NEXT, "master", at=2)
    moved = inbox.close(item.id, SLAVE_ONE, "handoff", MASTER_ONE)
    assert moved is not None and (moved.address, moved.state) == (FRONT, "pending")
    assert _held(inbox, moved) == [FRONT]


@pytest.mark.feature("master-answer-reaches-asker")
def test_a_handoff_to_a_worker_name_still_delivers_nothing(swarm: RedisStore, inbox: InboxStore) -> None:
    _seat(swarm, "eng-1@sw", WORKER, "eng")
    item = inbox.send("swarm", FRONT, "a notice")
    moved = inbox.close(item.id, SLAVE_ONE, "handoff", WORKER)
    assert moved is not None and (moved.address, moved.state) == (SLAVE, "handed_off")


@pytest.mark.feature("master-answer-reaches-asker")
@pytest.mark.parametrize("sender", [WORKER, "expert@abcdef-0007", "swarm", "swarm-cron"])
@pytest.mark.parametrize("address", [FRONT, MASTER_ONE])
def test_a_new_item_still_goes_to_the_slave(inbox: InboxStore, sender: str, address: str) -> None:
    assert _held(inbox, inbox.send(sender, address, "a new matter")) == [SLAVE]


@pytest.mark.feature("master-answer-reaches-asker")
def test_an_answer_to_a_cron_item_of_the_master_still_goes_to_the_slave(swarm: RedisStore, inbox: InboxStore) -> None:
    asked = InboxStore(swarm.redis, scheduler_cron=True).send(MASTER_ONE, WORKER, "the hourly question")
    assert _held(inbox, inbox.reply(asked.id, WORKER, "done")) == [SLAVE]


@pytest.mark.feature("master-answer-reaches-asker")
def test_an_answer_goes_to_the_slave_while_no_master_is_live(swarm: RedisStore, inbox: InboxStore) -> None:
    asked = inbox.send(MASTER_ONE, WORKER, "which one is it")
    swarm.put_agent(SLUG, AgentRecord(MASTER_ONE, "master", "master", seat=FRONT, state="finished"))
    assert _held(inbox, inbox.reply(asked.id, WORKER, "the first")) == [SLAVE]


@pytest.mark.feature("master-answer-reaches-asker")
@pytest.mark.parametrize("cron", [False, True])
def test_an_answer_to_a_master_that_left_its_seat_goes_to_the_slave(
    swarm: RedisStore, inbox: InboxStore, cron: bool
) -> None:
    asked = InboxStore(swarm.redis, scheduler_cron=cron).send(MASTER_ONE, WORKER, "which one is it")
    swarm.drop_agent(SLUG, MASTER_ONE)
    swarm.seats.occupy(FRONT, "", at=2)
    assert _held(inbox, inbox.reply(asked.id, WORKER, "the first")) == [SLAVE]


@pytest.mark.feature("master-answer-reaches-asker")
def test_an_answer_to_the_front_door_follows_the_stand_in(swarm: RedisStore, inbox: InboxStore) -> None:
    asked = inbox.send(MASTER_ONE, WORKER, "which one is it")
    stand_in.open_record(swarm.redis, SLUG, 0, stand_in.Candidate(SECOND, "spare"), "home", "", 1)
    assert _held(inbox, inbox.reply(asked.id, WORKER, "the first")) == [SECOND_SLAVE]


@pytest.mark.feature("master-answer-reaches-asker")
def test_the_live_check_plays_both_routes_and_fails_once_one_is_lost(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.feature_checks import master_answer
    from scripts.swarm import fresh_proof
    from scripts.swarm_v2 import slave_seats

    def nobody(*_: object) -> str:
        return ""

    assert fresh_proof.CHECKS["master-answer-reaches-asker"] is master_answer.reaches
    assert master_answer.main() == 0
    monkeypatch.setattr(slave_seats, "asking_seat", nobody)
    assert master_answer.main() == 1
