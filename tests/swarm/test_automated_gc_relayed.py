from unittest.mock import Mock, patch

import pytest

from scripts.inbox.relay import RELAYED
from scripts.inbox.store import InboxStore, Item
from scripts.swarm import automated_gc, idle
from tests.swarm.test_automated_gc_batched_reads import (
    ASKED_AT,
    LIMIT,
    MOST_REQUESTS,
    SLUG,
    START,
    opened,
    question,
    requests,
    runtime_of,
    started,
)

pytestmark = pytest.mark.unit


def shadow(controller: InboxStore, held: InboxStore, item: Item) -> None:
    assert controller.world != held.world
    raw = held.redis.hgetall(held.key("item", item.id))
    controller.redis.hset(controller.key("item", item.id), mapping=raw | {"state": "cancelled", "reason": RELAYED})


@pytest.mark.feature("automated-cleanup-skips-relayed-copies")
def test_a_relayed_copy_does_not_replace_an_open_activity_question() -> None:
    store = opened()
    agent = started(store, 1)
    runtime = runtime_of()
    assert automated_gc.run(SLUG, store, Mock(), runtime, ASKED_AT)
    held, asked = question(store, agent)
    controller = InboxStore(store.redis)
    shadow(controller, held, asked)

    assert automated_gc.run(SLUG, store, Mock(), runtime, ASKED_AT + LIMIT) == []
    state = automated_gc.state(store, SLUG, agent)
    assert state["request"] == asked.id
    assert state["answers"] == []
    assert state["idle_answers"] == 0
    assert held.get(asked.id).state not in {"done", "cancelled"}


@pytest.mark.feature("automated-cleanup-skips-relayed-copies")
@pytest.mark.parametrize("copied", ["question", "answer"])
def test_a_relayed_copy_does_not_hide_or_supply_an_activity_answer(copied: str) -> None:
    store = opened()
    agent = started(store, 1)
    runtime = runtime_of()
    assert automated_gc.run(SLUG, store, Mock(), runtime, ASKED_AT)
    held, asked = question(store, agent)
    answer = held.reply(asked.id, agent.name, automated_gc.IDLE_ANSWER)
    controller = InboxStore(store.redis)
    actual = next(world for world in controller.worlds() if world.redis.exists(world.key("item", answer.id)))
    if copied == "answer":
        assert actual.move_world(answer.id, held, "swarm", "answer held on another hive")
        actual = held
    shadow(controller, held if copied == "question" else actual, held.get(asked.id) if copied == "question" else answer)

    assert automated_gc.run(SLUG, store, Mock(), runtime, ASKED_AT + 1) == [
        f"recorded activity answer from {agent.name}"
    ]
    state = automated_gc.state(store, SLUG, agent)
    assert state["request"] == ""
    assert state["idle_answers"] == 1
    assert state["answers"] == [{"id": answer.id, "text": automated_gc.IDLE_ANSWER, "at": ASKED_AT + 1}]
    assert actual.get(answer.id).reason == "done: activity answer recorded"
    assert controller.get(asked.id if copied == "question" else answer.id).reason == RELAYED
    assert automated_gc.run(SLUG, store, Mock(), runtime, ASKED_AT + 2) == []
    assert automated_gc.state(store, SLUG, agent)["idle_answers"] == 1


@pytest.mark.feature("automated-cleanup-skips-relayed-copies")
def test_relayed_copies_keep_cleanup_requests_bounded_as_the_swarm_grows() -> None:
    counts: dict[int, int] = {}
    for count in (10, 40):
        store = opened()
        agents = [started(store, number) for number in range(count)]
        for agent in agents:
            idle.beat(store.redis, SLUG, agent.name, idle.IDLE, START)
        assert len(automated_gc.run(SLUG, store, Mock(), runtime_of(), ASKED_AT)) == count
        controller = InboxStore(store.redis)
        for agent in agents:
            held, asked = question(store, agent)
            if held.world != controller.world:
                shadow(controller, held, asked)
        counts[count] = requests(store, ASKED_AT + 1)
        assert [automated_gc.state(store, SLUG, agent)["answers"] for agent in agents] == [[]] * count
    assert counts[40] == counts[10]
    assert counts[40] < MOST_REQUESTS


@pytest.mark.feature("automated-cleanup-skips-relayed-copies")
def test_fresh_check_fails_if_cleanup_accepts_a_relayed_question_copy() -> None:
    from scripts.feature_checks.registered import cleanup_relayed_question
    from scripts.swarm import fresh_proof

    check = fresh_proof.CHECKS["cleanup-relayed-question"]
    assert check is cleanup_relayed_question.check
    assert check()
    with patch.object(automated_gc, "RELAYED", "ignored relay marker"):
        assert not check()
