"""Loud demotion in the seat memory: a note is lowered with who, why and the warrant it lost, a retirement may name
its live successor, retired notes can be listed, and neither write undoes another writer's change."""

import json
from collections.abc import Callable
from typing import Any

import pytest

from scripts.inbox import seats
from scripts.inbox.seats import SeatError, SeatMemory

SEAT = "master@rig"
KEPT = "one incident, never an order"
WARRANT = "the operator typed: freeze everything"


@pytest.fixture
def memory() -> SeatMemory:
    import fakeredis

    return SeatMemory(fakeredis.FakeRedis(decode_responses=True))


def _canon(memory: SeatMemory, text: str = "freeze two items", warrant: str = WARRANT) -> None:
    memory.learn(SEAT, "master@rig-1", text, at=1, maturity="canon", warrant=warrant)


def _race(memory: SeatMemory, monkeypatch: pytest.MonkeyPatch, write: Callable[[], object], times: int) -> None:
    opened = memory.redis.pipeline
    left = [times]

    def pipeline() -> Any:
        pipe = opened()
        read = pipe.lrange

        def lrange(*args: Any) -> Any:
            found = read(*args)
            if left[0]:
                left[0] -= 1
                write()
            return found

        pipe.lrange = lrange
        return pipe

    monkeypatch.setattr(memory.redis, "pipeline", pipeline)


@pytest.mark.feature("loud-demotion")
def test_demote_lowers_canon_and_records_who_why_and_the_warrant_it_lost(memory: SeatMemory) -> None:
    _canon(memory)

    entry = memory.demote(SEAT, 1, "insight", "master@rig-2", KEPT, at=9)

    assert entry == memory.learned(SEAT)[0]
    assert entry == {
        "occupant": "master@rig-1",
        "text": "freeze two items",
        "at": 1,
        "maturity": "insight",
        "ends_at": 9 + 7 * 86_400_000,
        "demotions": [
            {"from": "canon", "to": "insight", "by": "master@rig-2", "reason": KEPT, "at": 9, "warrant": WARRANT}
        ],
    }


@pytest.mark.feature("loud-demotion")
def test_each_demotion_is_kept_in_order_and_promotions_stay_as_they_were(memory: SeatMemory) -> None:
    memory.learn(SEAT, "master@rig-1", "held twice", at=1)
    memory.promote(SEAT, 1, "insight", "rig-eng-3", "held on three tasks", at=2)
    memory.promote(SEAT, 1, "canon", "operator", "ordered", at=3)

    memory.demote(SEAT, 1, "note", "operator", "no warrant", at=4)
    entry = memory.demote(SEAT, 1, "data", "master@rig-2", "stale", at=5)

    assert entry["maturity"] == "data"
    assert entry["demotions"] == [
        {"from": "canon", "to": "note", "by": "operator", "reason": "no warrant", "at": 4},
        {"from": "note", "to": "data", "by": "master@rig-2", "reason": "stale", "at": 5},
    ]
    assert entry["promotions"] == [
        {"from": "note", "to": "insight", "by": "rig-eng-3", "reason": "held on three tasks", "at": 2},
        {"from": "insight", "to": "canon", "by": "operator", "reason": "ordered", "at": 3},
    ]


@pytest.mark.parametrize(
    ("number", "maturity", "reason", "refusal"),
    [
        (2, "note", "no note 2", "seat master@rig has no learned note 2"),
        (0, "note", "no note 0", "seat master@rig has no learned note 0"),
        (-1, "note", "no note", "seat master@rig has no learned note -1"),
        (1, "insight", "same level", "learned note 1 is insight; demote only lowers it"),
        (1, "canon", "higher", "learned note 1 is insight; demote only lowers it"),
        (1, "note", " \t", "a demotion needs a reason"),
        (1, "law", "unknown", "maturity is one of data, note, insight, canon, not law"),
    ],
)
@pytest.mark.feature("loud-demotion")
def test_demote_refuses_anything_but_a_lowering_with_a_reason(
    memory: SeatMemory, number: int, maturity: str, reason: str, refusal: str
) -> None:
    memory.learn(SEAT, "master@rig-1", "only", at=1, maturity="insight")
    before = memory.learned(SEAT)

    with pytest.raises(SeatError) as refused:
        memory.demote(SEAT, number, maturity, "operator", reason, at=2)

    assert str(refused.value) == refusal
    assert memory.learned(SEAT) == before


@pytest.mark.feature("loud-demotion")
def test_a_retired_note_is_not_demoted(memory: SeatMemory) -> None:
    _canon(memory)
    memory.retire(SEAT, 1, "operator", "stale", at=2)
    before = memory.learned(SEAT)

    with pytest.raises(SeatError) as refused:
        memory.demote(SEAT, 1, "note", "operator", KEPT, at=3)

    assert str(refused.value) == "learned note 1 is retired; a retired note is not demoted"
    assert memory.learned(SEAT) == before


@pytest.mark.feature("loud-demotion")
def test_a_note_demoted_below_insight_leaves_the_other_seats_and_falls_under_the_cap(
    memory: SeatMemory, monkeypatch: pytest.MonkeyPatch
) -> None:
    _canon(memory)
    monkeypatch.setenv("AGENTIHOOKS_SEAT_LEARNED_CAP", "0")
    assert memory.prune("rig", at=5) == {SEAT: 0}

    memory.demote(SEAT, 1, "insight", "operator", KEPT, at=6)
    assert [note["number"] for note in memory.scoped("rig", "eng-1@rig")] == [1]
    memory.demote(SEAT, 1, "note", "operator", KEPT, at=7)

    assert memory.scoped("rig", "eng-1@rig") == []
    assert [note["number"] for note in memory.scoped("rig", SEAT)] == [1]
    assert memory.prune("rig", at=8) == {SEAT: 1}
    assert memory.learned(SEAT)[0]["retired"] == {"by": "cap", "reason": "AGENTIHOOKS_SEAT_LEARNED_CAP=0", "at": 8}


@pytest.mark.feature("loud-demotion")
def test_a_retirement_names_its_live_successor_only_when_given(memory: SeatMemory) -> None:
    for text in ("first", "second", "third"):
        memory.learn(SEAT, "master@rig-1", text, at=1)

    named = memory.retire(SEAT, 1, "operator", "replaced", at=5, successor=3)
    plain = memory.retire(SEAT, 2, "master@rig-2", "stale", at=6)

    assert named["retired"] == {"by": "operator", "reason": "replaced", "at": 5, "successor": 3}
    assert plain["retired"] == {"by": "master@rig-2", "reason": "stale", "at": 6}
    assert [note.get("retired") for note in memory.learned(SEAT)] == [named["retired"], plain["retired"], None]


@pytest.mark.feature("loud-demotion")
def test_the_first_note_of_a_seat_can_succeed_a_later_one(memory: SeatMemory) -> None:
    for text in ("first", "second"):
        memory.learn(SEAT, "master@rig-1", text, at=1)

    named = memory.retire(SEAT, 2, "operator", "replaced", at=5, successor=1)

    assert named["retired"] == {"by": "operator", "reason": "replaced", "at": 5, "successor": 1}


@pytest.mark.parametrize(
    ("successor", "refusal"),
    [
        (1, "learned note 1 cannot be its own successor"),
        (4, "seat master@rig has no learned note 4 to succeed note 1"),
        (0, "seat master@rig has no learned note 0 to succeed note 1"),
        (2, "learned note 2 is retired and cannot succeed note 1"),
    ],
)
@pytest.mark.feature("loud-demotion")
def test_a_retirement_refuses_a_successor_that_is_itself_missing_or_retired(
    memory: SeatMemory, successor: int, refusal: str
) -> None:
    for text in ("first", "second", "third"):
        memory.learn(SEAT, "master@rig-1", text, at=1)
    memory.retire(SEAT, 2, "operator", "stale", at=2)

    with pytest.raises(SeatError) as refused:
        memory.retire(SEAT, 1, "operator", "replaced", at=3, successor=successor)

    assert str(refused.value) == refusal
    assert "retired" not in memory.learned(SEAT)[0]


@pytest.mark.feature("loud-demotion")
def test_the_retired_notes_are_listed_in_the_scope_of_the_live_ones(memory: SeatMemory) -> None:
    memory.learn(SEAT, "master@rig-1", "master note", at=1)
    memory.learn(SEAT, "master@rig-1", "master insight", at=2, maturity="insight")
    memory.learn("eng-1@rig", "rig-eng-1", "engineer note", at=3)
    memory.learn("eng-1@rig", "rig-eng-1", "engineer live", at=4)
    memory.retire(SEAT, 1, "operator", "stale", at=5)
    memory.retire(SEAT, 2, "operator", "wrong", at=6)
    memory.retire("eng-1@rig", 1, "operator", "replaced", at=7, successor=2)

    def listed(address: str, every: bool) -> list[tuple[str, int]]:
        found = memory.scoped("rig", address, all_seats=every, retired=True)
        return [(note["seat"], note["number"]) for note in found]

    assert listed("eng-1@rig", False) == [("eng-1@rig", 1), (SEAT, 2)]
    assert listed(SEAT, False) == [(SEAT, 1), (SEAT, 2)]
    assert listed("qa-1@rig", True) == [("eng-1@rig", 1), (SEAT, 1), (SEAT, 2)]
    assert memory.scoped("rig", "eng-1@rig", retired=True)[0]["retired"] == {
        "by": "operator",
        "reason": "replaced",
        "at": 7,
        "successor": 2,
    }
    assert [(note["seat"], note["number"]) for note in memory.scoped("rig", SEAT, all_seats=True)] == [("eng-1@rig", 2)]


@pytest.mark.feature("loud-demotion")
def test_a_demotion_keeps_the_change_another_writer_made_in_between(
    memory: SeatMemory, monkeypatch: pytest.MonkeyPatch
) -> None:
    _canon(memory)
    key = memory.key(SEAT, "learned")
    other = {**memory.learned(SEAT)[0], "text": "rewritten by another writer"}
    _race(memory, monkeypatch, lambda: memory.redis.lset(key, 0, json.dumps(other)), times=1)

    entry = memory.demote(SEAT, 1, "note", "operator", KEPT, at=9)

    assert entry == memory.learned(SEAT)[0]
    assert (entry["text"], entry["maturity"]) == ("rewritten by another writer", "note")


@pytest.mark.feature("loud-demotion")
def test_a_retirement_is_refused_once_another_writer_retired_the_note_in_between(
    memory: SeatMemory, monkeypatch: pytest.MonkeyPatch
) -> None:
    memory.learn(SEAT, "master@rig-1", "only", at=1)
    key = memory.key(SEAT, "learned")
    capped = {**memory.learned(SEAT)[0], "retired": {"by": "cap", "reason": "AGENTIHOOKS_SEAT_LEARNED_CAP=0", "at": 4}}
    _race(memory, monkeypatch, lambda: memory.redis.lset(key, 0, json.dumps(capped)), times=1)

    with pytest.raises(SeatError) as refused:
        memory.retire(SEAT, 1, "operator", "stale", at=5)

    assert str(refused.value) == "learned note 1 is already retired"
    assert memory.learned(SEAT)[0]["retired"]["by"] == "cap"


@pytest.mark.parametrize(
    ("times", "written"), [(seats.LEARNED_WRITE_ATTEMPTS - 1, True), (seats.LEARNED_WRITE_ATTEMPTS, False)]
)
@pytest.mark.feature("loud-demotion")
def test_a_write_gives_up_naming_the_note_when_the_seat_never_stops_changing(
    memory: SeatMemory, monkeypatch: pytest.MonkeyPatch, times: int, written: bool
) -> None:
    memory.learn(SEAT, "master@rig-1", "only", at=1, maturity="insight")
    _race(
        memory,
        monkeypatch,
        lambda: memory.redis.rpush(memory.key(SEAT, "learned"), json.dumps({"text": "more"})),
        times,
    )

    if written:
        assert memory.demote(SEAT, 1, "note", "operator", KEPT, at=9)["maturity"] == "note"
    else:
        with pytest.raises(SeatError) as refused:
            memory.demote(SEAT, 1, "note", "operator", KEPT, at=9)
        assert str(refused.value) == "seat master@rig kept changing; learned note 1 could not be written"
    assert (memory.learned(SEAT)[0]["maturity"] == "note") is written
