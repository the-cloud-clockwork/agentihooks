"""Phases that close together are told to the master in one message, sent ten minutes after the first of them closed."""

from typing import Any

import pytest

from scripts.feature_checks import phases_told_together
from scripts.inbox.store import InboxStore
from scripts.swarm import cli, fresh_proof, phases
from scripts.swarm.store import RedisStore, SwarmConfig
from scripts.tick.steps import tasks

pytestmark = pytest.mark.unit

SLUG = "sw"
TEN_MINUTES = 10 * 60_000


class Ledger:
    """A ledger whose phase checkboxes change the document the next pass reads."""

    def __init__(self) -> None:
        self.doc: dict[str, Any] = {"phases": [], "tasks": []}

    def add(self, phase_id: str, title: str, *task_ids: str, state: str = "done", **fields: Any) -> None:
        self.doc["phases"].append({"id": phase_id, "title": title, **fields})
        self.doc["tasks"] += [{"id": name, "phase": phase_id, "state": state} for name in task_ids]

    def set_phase(self, slug: str, phase_id: str, done: bool, status: str) -> None:
        next(row for row in self.doc["phases"] if row["id"] == phase_id)["done"] = done


class Swarm:
    """The planning and phase pass of one swarm, run at a time the test moves."""

    def __init__(self) -> None:
        from tests.store_double import StoreDouble

        self.store = RedisStore(StoreDouble())
        self.store.create(SwarmConfig(SLUG, "/repo", max_eng=1, max_ci=0, state="running"))
        self.inbox: Any = InboxStore(self.store.redis)
        self.ledger = Ledger()
        self.at = 1_000_000

    def run(self, after_ms: int = 0) -> None:
        self.at += after_ms
        writer = tasks.phase_writer(SLUG, self.ledger, self.inbox, self.store, {})
        for item in cli._phase_steps(self.inbox, self.store, SLUG, self.ledger.doc, self.ledger):
            if not isinstance(item, str):
                writer(item)

    def told(self) -> list[str]:
        return [item.text for item in InboxStore(self.store.redis).inbox(f"master@{SLUG}")]


@pytest.fixture
def swarm(monkeypatch: pytest.MonkeyPatch) -> Swarm:
    found = Swarm()
    monkeypatch.setattr(phases, "now_ms", lambda: found.at, raising=False)
    return found


@pytest.mark.feature("phases-told-together")
def test_thirty_phases_closed_in_one_pass_are_told_in_one_message_with_ten_names(swarm: Swarm) -> None:
    for n in range(30):
        swarm.ledger.add(f"p{n:02}", f"Old work {n:02}", f"t{n}")
    swarm.run()
    assert all(row["done"] for row in swarm.ledger.doc["phases"]) and swarm.told() == []
    swarm.run(TEN_MINUTES - 1)
    assert swarm.told() == []
    swarm.run(1)
    names = "; ".join(f"p{n:02} Old work {n:02} (1)" for n in range(10))
    assert swarm.told() == [
        f"For your information: 30 phases are done, each with its count of closed tasks: {names}; and 20 more."
    ]
    swarm.run(TEN_MINUTES)
    assert len(swarm.told()) == 1


@pytest.mark.feature("phases-told-together")
def test_a_phase_closed_within_ten_minutes_joins_the_message_and_a_later_one_gets_its_own(swarm: Swarm) -> None:
    swarm.ledger.add("p1", "First", "t1")
    swarm.run()
    swarm.ledger.add("p2", "Second", "t2")
    swarm.run(TEN_MINUTES - 1)
    swarm.ledger.add("p3", "Third", "t3")
    swarm.run(1)
    both = "For your information: 2 phases are done, each with its count of closed tasks: p1 First (1); p2 Second (1)."
    assert swarm.told() == [both]
    swarm.run(TEN_MINUTES - 1)
    assert swarm.told() == [both]
    swarm.run(1)
    assert sorted(swarm.told()) == [both, "For your information: phase p3 Third is done, all 1 tasks closed."]


@pytest.mark.feature("phases-told-together")
def test_an_ordered_phase_and_every_phase_of_several_tasks_are_named_before_the_rest(swarm: Swarm) -> None:
    for n in range(12):
        swarm.ledger.add(f"a{n:02}", "Small", f"s{n}")
    for n in range(11):
        swarm.ledger.add(f"m{n:02}", "Large", f"l{n}", f"k{n}")
    swarm.ledger.add("z", "His order", "t", ordered={"at": 5, "by": "operator", "quote": "do it"})
    swarm.run()
    swarm.run(TEN_MINUTES)
    (text,) = swarm.told()
    assert "24 phases are done" in text and "z His order (1)" in text
    assert all(f"m{n:02} Large (2)" in text for n in range(11))
    assert "Small" not in text and text.endswith("and 12 more.")


@pytest.mark.feature("phases-told-together")
def test_a_phase_made_to_plan_one_thin_task_sends_nothing_unless_it_is_ordered(swarm: Swarm) -> None:
    swarm.ledger.add("enhance-promo-1-0", "Plan the thin task Promotion red: lint", "promo-1-0")
    swarm.run()
    swarm.run(TEN_MINUTES)
    assert swarm.ledger.doc["phases"][0]["done"] and swarm.told() == []
    swarm.ledger.add("enhance-t2", "Plan the thin task Two", "t2", ordered={"at": 5})
    swarm.ledger.add("enhance-t3", "Plan the thin task Three", "t3", "t4")
    swarm.ledger.add("enhance-t5", "Named like one", "t6")
    swarm.run()
    swarm.run(TEN_MINUTES)
    (text,) = swarm.told()
    assert "3 phases are done" in text


@pytest.mark.feature("phases-told-together")
def test_a_phase_reopened_before_the_message_is_left_out_of_it(swarm: Swarm) -> None:
    swarm.ledger.add("p1", "First", "t1")
    swarm.ledger.add("p2", "Second", "t2")
    swarm.run()
    swarm.ledger.doc["tasks"].append({"id": "t3", "phase": "p1", "state": "open"})
    swarm.run(1)
    reopened = "For your information: phase p1 First reopened for t3."
    assert swarm.told() == [reopened]
    swarm.run(TEN_MINUTES)
    assert sorted(swarm.told()) == ["For your information: phase p2 Second is done, all 1 tasks closed.", reopened]


@pytest.mark.feature("phases-told-together")
def test_a_pass_that_ends_between_the_send_and_the_clean_up_sends_no_second_message(
    swarm: Swarm, monkeypatch: pytest.MonkeyPatch
) -> None:
    def lost(*args: Any) -> None:
        raise ConnectionError("store gone")

    swarm.ledger.add("p1", "First", "t1")
    swarm.run()
    with monkeypatch.context() as broken:
        broken.setattr(swarm.store.redis, "hdel", lost)
        with pytest.raises(ConnectionError):
            swarm.run(TEN_MINUTES)
    swarm.ledger.add("p2", "Second", "t2")
    swarm.run(1)
    assert swarm.told() == ["For your information: phase p1 First is done, all 1 tasks closed."]
    swarm.run(TEN_MINUTES)
    assert sorted(swarm.told()) == [
        "For your information: phase p1 First is done, all 1 tasks closed.",
        "For your information: phase p2 Second is done, all 1 tasks closed.",
    ]


@pytest.mark.feature("phases-told-together")
def test_the_message_asks_for_no_work_and_a_swarm_with_no_closed_phase_keeps_nothing(swarm: Swarm) -> None:
    before = set(swarm.store.redis.keys("*"))
    swarm.run()
    assert set(swarm.store.redis.keys("*")) == before
    swarm.ledger.add("p1", "First", "t1")
    swarm.run()
    swarm.run(TEN_MINUTES)
    assert [item.fyi for item in swarm.inbox.inbox(f"master@{SLUG}")] == [True]
    assert not swarm.store.redis.exists(swarm.store.key(SLUG, "phases-done"))


@pytest.mark.feature("phases-told-together")
def test_the_fresh_session_check_fails_once_a_phase_is_told_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    assert fresh_proof.CHECKS["phases-told-together"] is phases_told_together.once
    assert phases_told_together.once()
    monkeypatch.setattr(phases, "COLLECT_MS", 0)
    assert not phases_told_together.once()
