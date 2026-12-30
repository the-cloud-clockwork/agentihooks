"""The front door whose finished handoff the operator's keep going took back: beside two live masters it leads, messages
its slave and relays onto a task, until his handoff word, a seated successor or another ending takes the seat."""

from collections.abc import Callable
from dataclasses import asdict, replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.handoff import transfers
from scripts.inbox import cli as inbox_cli
from scripts.inbox import exits
from scripts.inbox.store import InboxError, InboxStore
from scripts.swarm import (
    fresh_proof,
    idle,
    master_move,
    master_retire,
    master_stall,
    operator_grace,
    reboot,
    resume,
    tick_master,
)
from scripts.swarm.store import MASTER, SLAVE, AgentRecord, RedisStore
from scripts.swarm_v2 import master_fence, masters
from tests.acceptance.test_master_seat_words import GOES, SLUG, STAYS, Normal
from tests.quick.test_master_grace import Clock, clock

pytestmark = pytest.mark.unit
_fixture = clock

LEAD, SECOND, THIRD = masters.seats(SLUG, 3)
SLAVE_SEAT = f"{SLAVE}@{SLUG}"
DOC = {"phases": [{"id": "p1"}], "tasks": [{"id": "t1", "phase": "p1"}]}


class Front(Normal):
    """The lead of a swarm of three live masters, launched with an execution of its own, and its slave."""

    def __init__(self, clock: Clock, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        super().__init__(clock, monkeypatch, tmp_path)
        masters.MasterSeats(self.store.redis).set_count(SLUG, 3)
        self.name = self.seat(MASTER, MASTER, LEAD)
        monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", self.name)
        self.environ["AGENTIHOOKS_AGENT_NAME"] = self.name
        self.runtime.live = {self.name}
        for seat in (SECOND, THIRD):
            self.seat(MASTER, seat.partition("@")[0], seat)
        self.seat(SLAVE, SLAVE, SLAVE_SEAT)

    def seat(self, lane: str, task: str, address: str, previous: str = "") -> str:
        name: str = self.store.next_name(SLUG, lane, 1)
        record = AgentRecord(name, lane, task, pane_id=f"p-{name}", seat=address, harness="claude", started_at=1)
        self.store.start_execution(SLUG, replace(record, state="working"), previous)
        self.store.seats.occupy(address, name, 1)
        return name

    @property
    def master(self) -> AgentRecord:
        return next(agent for agent in self.store.agents(SLUG) if agent.name == self.name)

    def taken_back(self) -> None:
        self.hand_off()
        assert self.master.state == "finished"
        self.types("keep going")
        self.answers()
        self.clock.seconds += 900

    def seats(self) -> master_fence.Seats:
        return master_fence.Seats(SLUG, self.store, {})

    def message(self) -> str:
        """What the front door gets back for a message to its slave, empty when it landed."""
        args = {"address": SLAVE_SEAT, "text": "Read the figures", "fyi": False}
        inbox = InboxStore(self.store.redis, session_id="s1")
        try:
            sent = inbox_cli.apply(inbox, {"op": "send", "by": self.name, "item": "i-send", "args": args})
        except InboxError as error:
            return str(error)
        assert inbox.get(sent["id"]).address == SLAVE_SEAT
        return ""

    def relay(self) -> list[str]:
        """The refusals of a relay of the front door onto a task of the ledger."""
        op = {"op": "relay", "id": "r-1", "by": self.name, "item": "tasks/t1", "text": "Go", "quote": "go on with it"}
        ctx = SimpleNamespace(author=str, refused=[], meta={}, stamps={}, rev=1, at=1)
        fence: Any = master_fence.Fence(SLUG, connect=lambda: self.store.redis)
        assert fence.apply(DOC, op, ctx, lambda *_: True) is not bool(ctx.refused)
        return ctx.refused


@pytest.fixture
def front(clock: Clock, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Front:
    return Front(clock, monkeypatch, tmp_path)


def _refused(front: Front, owner: str, writer: str) -> None:
    assert front.message().startswith(f"tasks/{SLAVE} belongs to {owner}, so {writer} cannot message its claimant")
    assert front.relay() == [f"tasks/t1 belongs to {owner}, so {writer} cannot relay onto it"]


@pytest.mark.feature("front-door-taken-back")
def test_a_front_door_he_took_back_leads_messages_its_slave_and_relays(front: Front) -> None:
    front.taken_back()
    seats = front.seats()
    assert (seats.live, seats.lead) == ([LEAD, SECOND, THIRD], LEAD)
    assert (front.message(), front.relay()) == ("", [])
    assert master_fence.measurements(front.store.redis, SLUG) == {"master_write_refusals_total": 0}


@pytest.mark.feature("front-door-taken-back")
def test_his_handoff_word_ends_it_again(front: Front) -> None:
    front.taken_back()
    front.types("handoff now")
    front.answers()
    front.clock.seconds += 301
    assert front.reap() == GOES
    assert front.seats().live == [SECOND, THIRD]
    _refused(front, SECOND, front.name)


@pytest.mark.feature("front-door-taken-back")
def test_a_seated_successor_wins_over_his_keep_going(front: Front) -> None:
    front.hand_off()
    successor = front.seat(MASTER, MASTER, LEAD, front.master.execution_id)
    front.types("keep going")
    assert front.master.state == "finished"
    assert masters.held(front.store.redis, SLUG, front.store.agents(SLUG))[LEAD] == successor
    _refused(front, LEAD, front.name)


def _stored(front: Front) -> tuple[idle.Word, int | None]:
    """His last word to the older master and the time he last typed to it, as the store holds them."""
    redis = front.store.redis
    return idle.last_order(redis, SLUG, front.name), idle.last_prompt(redis, SLUG, front.name)


@pytest.mark.feature("front-door-taken-back")
def test_his_word_and_its_time_are_stored_beside_a_successor_that_lives(front: Front) -> None:
    front.hand_off()
    front.seat(MASTER, MASTER, LEAD, front.master.execution_id)
    front.types("keep going")
    assert _stored(front) == ((front.now_ms, idle.KEEP), front.now_ms)
    front.answers()
    front.clock.seconds += 900
    assert operator_grace.seats(front.store, SLUG, {front.name}, front.now_ms) == {}


def _handed_off(front: Front, newer: AgentRecord) -> None:
    operator_grace.hand_off(front.store, SLUG, newer, front.now_ms)


def _ended_otherwise(front: Front, newer: AgentRecord) -> None:
    operator_grace.end(front.store, SLUG, newer)


@pytest.mark.feature("front-door-taken-back")
@pytest.mark.parametrize("finish", [_handed_off, _ended_otherwise])
def test_keep_going_to_an_older_master_counts_once_its_newer_one_finished(
    front: Front, finish: Callable[[Front, AgentRecord], None]
) -> None:
    front.hand_off()
    name = front.seat(MASTER, MASTER, LEAD, front.master.execution_id)
    finish(front, next(agent for agent in front.store.agents(SLUG) if agent.name == name))
    front.types("keep going")
    assert _stored(front) == ((front.now_ms, idle.KEEP), front.now_ms)
    front.answers()
    front.clock.seconds += 900
    assert front.reap() == STAYS
    assert operator_grace.seats(front.store, SLUG, {front.name}, front.now_ms) == {LEAD: front.name}
    exits.settle(InboxStore(front.store.redis), name, "", "exited")
    assert front.store.drop_agent(SLUG, name)
    assert front.reap() == STAYS
    front.store.execution_registry.archive(SLUG)
    assert front.reap() == STAYS
    assert front.master.state == "working"
    assert front.store.seats.occupant(LEAD).occupant == front.name
    assert (front.seats().lead, front.message(), front.relay()) == (LEAD, "", [])


@pytest.mark.feature("front-door-taken-back")
def test_one_asked_to_retire_is_not_counted(front: Front) -> None:
    front.taken_back()
    said = master_retire.hold(front.store, SLUG, front.master, "the swarm shrinks", True, front.now_ms)
    assert said == f"asked {front.name} for a handoff before retiring it: the swarm shrinks"
    assert front.seats().live == [SECOND, THIRD]


def _recycled(front: Front, _patch: pytest.MonkeyPatch) -> None:
    from tests.swarm.test_tick import tasks

    master_stall.recycle(SLUG, front.store, tasks(), front.master, "recovery", front.now_ms, master_stall.STALLED)


def _moved(front: Front, patch: pytest.MonkeyPatch) -> None:
    patch.setattr(master_move, "target", lambda *_: "")
    master_move._leave(SLUG, front.store.config(SLUG), front.store, front.master, 600_000, front.now_ms)


def _superseded(front: Front, _patch: pytest.MonkeyPatch) -> None:
    from scripts.swarm import idle

    idle.beat(front.store.redis, SLUG, front.name, idle.WORKING, 1)
    assert master_move.supersede(front.store, SLUG, set(), front.now_ms) == [front.name]


def _suspect(front: Front, _patch: pytest.MonkeyPatch) -> None:
    from scripts.swarm import idle

    idle.beat(front.store.redis, SLUG, front.name, idle.WORKING, 1)
    front.store.put_agent(SLUG, replace(front.master, state=tick_master.SUSPECT))
    assert tick_master._finish_dead(front.store, SLUG, front.runtime, front.now_ms)


def _waiter(front: Front, agent: AgentRecord) -> AgentRecord:
    """Another agent on the seat of ``agent``, which holds it and waits for a restore decision."""
    name: str = front.store.next_name(SLUG, agent.lane, 1)
    waiter = AgentRecord(name, agent.lane, agent.task, seat=agent.seat, state=resume.AWAITING)
    front.store.put_agent(SLUG, waiter)
    front.store.seats.occupy(agent.seat, name, front.now_ms)
    return waiter


def _attempted(front: Front, agent: AgentRecord) -> None:
    context = resume.RestoreContext(front.runtime, front.now_ms, None)
    assert resume._attempt(front.store, SLUG, agent, "/repo", context, {"id": "tr-1"}).outcome == resume.REFUSED


def _restored_second(front: Front, _patch: pytest.MonkeyPatch) -> None:
    waiter = _waiter(front, front.master)
    _attempted(front, front.master)
    operator_grace.end(front.store, SLUG, waiter)


def _rebooted_second(front: Front, _patch: pytest.MonkeyPatch) -> None:
    waiter = _waiter(front, front.master)
    ledger = SimpleNamespace(notify=lambda *_: None)
    assert "was not left waiting" in reboot._await_decision(SLUG, front.store, ledger, front.master, front.now_ms)
    operator_grace.end(front.store, SLUG, waiter)


def _started_fresh(front: Front, _patch: pytest.MonkeyPatch) -> None:
    front.store.put_agent(SLUG, replace(front.master, state=resume.AWAITING))
    moved = transfers.record(front.store, SLUG, front.master, "restore", "", front.now_ms)
    row = resume.Outcome(front.name, MASTER, MASTER, resume.AWAITING, "", at=front.now_ms, transfer=moved["id"])
    front.store.put_restored(SLUG, [asdict(row)])
    resume.decide(front.store, SLUG, front.name, "fresh", front.runtime, front.now_ms, None)


@pytest.mark.feature("front-door-taken-back")
def test_an_engineer_refused_beside_a_waiting_one_ends_without_touching_handoff_marks(
    front: Front, monkeypatch: pytest.MonkeyPatch
) -> None:
    name = front.seat("eng", "t1", f"eng-1@{SLUG}")
    engineer = next(agent for agent in front.store.agents(SLUG) if agent.name == name)
    _waiter(front, engineer)
    deleted: list[str] = []
    monkeypatch.setattr(front.store.redis, "delete", lambda *keys: deleted.extend(keys))
    _attempted(front, engineer)
    assert next(agent for agent in front.store.agents(SLUG) if agent.name == name).state == "finished"
    assert [key for key in deleted if "operator-grace" in key] == []


@pytest.mark.feature("front-door-taken-back")
@pytest.mark.parametrize(
    "ended", [_recycled, _moved, _superseded, _suspect, _restored_second, _rebooted_second, _started_fresh]
)
def test_an_older_keep_going_never_brings_back_a_master_ended_for_another_reason(
    front: Front, monkeypatch: pytest.MonkeyPatch, ended: Callable[[Front, pytest.MonkeyPatch], None]
) -> None:
    front.taken_back()
    assert front.reap() == STAYS
    ended(front, monkeypatch)
    assert operator_grace.seats(front.store, SLUG, {front.name}, front.now_ms) == {}
    assert front.reap() == GOES
    assert front.master.state == "finished"
    assert front.seats().live == [SECOND, THIRD]


def _kept_marks(store: RedisStore, slug: str, agent: AgentRecord) -> None:
    store.put_agent(slug, replace(agent, state="finished"))


FAULTS: dict[str, tuple[str, Any]] = {
    "never taken back": ("take_back", lambda *_: None),
    "his handoff word ignored": ("lifted_at", lambda *_: 1 << 60),
    "a later ending keeps the handoff": ("end", _kept_marks),
}


@pytest.mark.feature("front-door-taken-back")
@pytest.mark.parametrize("fault", ["", *FAULTS])
def test_the_fresh_session_check_fails_on_each_fault(monkeypatch: pytest.MonkeyPatch, fault: str) -> None:
    if fault:
        monkeypatch.setattr(operator_grace, *FAULTS[fault])
    assert fresh_proof._observe("front-door-taken-back") is not bool(fault)
