"""A comment of a live master seat on a claimed task is one inbox item for the live holder of that task."""

from typing import Any

import pytest

from scripts.inbox.store import InboxStore
from scripts.swarm import operator_mail
from scripts.swarm.store import MASTER, SLAVE, AgentRecord, RedisStore, SwarmConfig
from scripts.swarm_ledger.watch_ledger import line

SLUG = "sw"
HOLDER = AgentRecord("engineer@a1b2c3-0004", "eng", "t1", pane_id="p1", seat=f"eng-1@{SLUG}")
FRONT = AgentRecord("master@a1b2c3-0001", MASTER, MASTER, pane_id="pm", seat=f"master@{SLUG}")
SECOND = AgentRecord("master@a1b2c3-0002", MASTER, MASTER, pane_id="pn", seat=f"master-2@{SLUG}")
HAND = AgentRecord("slave@a1b2c3-0003", SLAVE, SLAVE, pane_id="ps", seat=f"slave@{SLUG}")
ORDER = "Rebase on dev first, then land"

Swarm = tuple[RedisStore, InboxStore]
Row = dict[str, Any]


@pytest.fixture
def swarm() -> Swarm:
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    store.create(SwarmConfig(SLUG, "/repo", 1, 1))
    for agent in (HOLDER, FRONT, SECOND, HAND):
        store.put_agent(SLUG, agent)
        store.seats.occupy(agent.seat, agent.name, 1)
    return store, InboxStore(store.redis)


def finish(swarm: Swarm, agent: AgentRecord) -> None:
    store, _ = swarm
    store.put_agent(SLUG, AgentRecord(agent.name, agent.lane, agent.task, state="finished", seat=agent.seat))


def wrote(by: str = FRONT.name, **extra: Any) -> Row:
    return {
        "rev": 5,
        "at": 5,
        "by": by,
        "kind": "comment added",
        "target": "tasks/t1",
        "id": "c-5",
        "text": ORDER,
        **extra,
    }


def ledger(event: Row, claimed_by: str = HOLDER.name, **entry: Any) -> Row:
    comment = {"id": event["id"], "by": event["by"], "at": 5, "text": ORDER, **entry}
    return {"tasks": [{"id": "t1", "state": "claimed", "claimed_by": claimed_by, "comments": [comment]}]}


def relay(swarm: Swarm, event: Row, doc: Row | None = None) -> None:
    store, inbox = swarm
    operator_mail.relay(inbox, store, SLUG, doc or ledger(event), [event], line)


def waiting(swarm: Swarm) -> list[Any]:
    return list(swarm[1].pending())


@pytest.mark.feature("inbox-master-task-comments")
@pytest.mark.parametrize("writer", [FRONT, SECOND, HAND], ids=["front", "second", "slave"])
def test_a_live_master_seats_comment_is_one_item_for_the_holder(swarm: Swarm, writer: AgentRecord) -> None:
    relay(swarm, wrote(writer.name))
    [item] = waiting(swarm)
    assert (item.address, item.sender, item.fyi) == (HOLDER.seat, writer.name, False)
    assert ORDER in item.text and "tasks/t1" in item.text


@pytest.mark.feature("inbox-master-task-comments")
def test_the_holders_answer_is_not_tied_to_the_ledger_entry(swarm: Swarm) -> None:
    relay(swarm, wrote())
    [item] = waiting(swarm)
    assert swarm[1].entry_of(item.id) == ""


@pytest.mark.feature("inbox-master-task-comments")
def test_a_comment_that_amends_the_writers_last_one_arrives_with_its_whole_text(swarm: Swarm) -> None:
    event = wrote(kind="comment edited", diff=["-Rebase", "+Rebase on dev first, then land"])
    del event["text"]
    relay(swarm, event)
    [item] = waiting(swarm)
    assert ORDER in item.text and "diff" not in item.text


@pytest.mark.feature("inbox-master-task-comments")
def test_the_same_comment_relayed_twice_is_one_item(swarm: Swarm) -> None:
    relay(swarm, wrote())
    relay(swarm, wrote())
    assert len(waiting(swarm)) == 1


@pytest.mark.feature("inbox-master-task-comments")
@pytest.mark.parametrize(
    ("event", "claimed_by", "entry"),
    [
        (wrote(), FRONT.name, {}),
        (wrote(), "", {}),
        (wrote(), "engineer@a1b2c3-0009", {}),
        (wrote("master@a1b2c3-0008"), HOLDER.name, {}),
        (wrote("engineer@a1b2c3-0007"), HOLDER.name, {}),
        (wrote("swarm"), HOLDER.name, {}),
        (wrote(), HOLDER.name, {"to": "operator"}),
        (wrote(), HOLDER.name, {"notice": True}),
        (wrote(released=True), HOLDER.name, {}),
        (wrote(target="phases/p1"), HOLDER.name, {}),
        (wrote(kind="comment deleted"), HOLDER.name, {}),
        (wrote(kind="comment edited", diff=["+x"]), HOLDER.name, {"by": HOLDER.name}),
    ],
    ids=[
        "holds it itself",
        "nobody holds it",
        "holder unknown",
        "seat not live",
        "an engineer",
        "the swarm",
        "answers the operator",
        "a notice",
        "released scope",
        "on a phase",
        "a deletion",
        "edits another's words",
    ],
)
def test_no_item_is_sent(swarm: Swarm, event: Row, claimed_by: str, entry: Row) -> None:
    relay(swarm, event, ledger(event, claimed_by, **entry))
    assert waiting(swarm) == []


@pytest.mark.feature("inbox-master-task-comments")
@pytest.mark.parametrize(("gone", "writer"), [(HOLDER, FRONT), (FRONT, FRONT), (FRONT, HAND), (HAND, HAND)])
def test_no_item_is_sent_once_the_holder_or_the_seat_is_gone(
    swarm: Swarm, gone: AgentRecord, writer: AgentRecord
) -> None:
    finish(swarm, gone)
    relay(swarm, wrote(writer.name))
    assert waiting(swarm) == []
