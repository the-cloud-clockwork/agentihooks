"""A seat note stores its end seven days after it is written; canon stores none, its end is counted (test_canon_ends)."""

import json
from typing import Any

import pytest

from scripts import ttl
from scripts.inbox.seats import SeatMemory
from tests.swarm.test_cli import env as env

DAY = ttl.DAY_MS


@pytest.mark.feature("instruction-ttl-notes")
def test_a_new_note_ends_seven_days_out_and_canon_carries_no_end(env: tuple[Any, Any, Any]) -> None:
    store, _, _ = env
    memory = SeatMemory(store.redis)
    memory.learn("eng-1@sw", "agent", "a note", 1000, "note")
    memory.learn("eng-1@sw", "master", "a canon", 1000, "canon", warrant="operator, 15 December")
    note, canon = memory.learned("eng-1@sw")
    assert note["ends_at"] == 1000 + 7 * DAY
    assert "ends_at" not in canon


@pytest.mark.feature("instruction-ttl-notes")
def test_expiry_retires_ended_notes_by_ttl_and_keeps_canon_and_live_ones(env: tuple[Any, Any, Any]) -> None:
    store, _, _ = env
    memory = SeatMemory(store.redis)
    seat = "eng-1@sw"
    now = 30 * DAY
    rows = [
        {"occupant": "a", "text": "legacy note", "at": now - 8 * DAY, "maturity": "note"},
        {"occupant": "a", "text": "legacy insight", "at": now - 8 * DAY, "maturity": "insight"},
        {"occupant": "a", "text": "old canon", "at": 0, "maturity": "canon"},
        {"occupant": "a", "text": "fresh data", "at": now - DAY, "maturity": "data"},
        {"occupant": "a", "text": "ended", "at": now - DAY, "ends_at": now, "maturity": "note"},
    ]
    store.redis.rpush(memory.key(seat, "learned"), *(json.dumps(row) for row in rows))
    store.redis.sadd(memory.learned_index("sw"), seat)
    assert memory.prune("sw", now) == {seat: 0}
    assert memory.prune("sw", now, ended=True) == {seat: 3}
    notes = memory.learned(seat)
    retired = [note["text"] for note in notes if note.get("retired", {}).get("by") == "ttl"]
    assert retired == ["legacy note", "legacy insight", "ended"]
    assert [note["text"] for note in notes if "retired" not in note] == ["old canon", "fresh data"]


@pytest.mark.feature("instruction-ttl-notes")
def test_promotion_and_demotion_restamp_the_end_and_canon_carries_none(env: tuple[Any, Any, Any]) -> None:
    store, _, _ = env
    memory = SeatMemory(store.redis)
    seat = "eng-1@sw"
    memory.learn(seat, "agent", "a note", 1000, "note")
    assert memory.promote(seat, 1, "insight", "master", "held twice", 5 * DAY)["ends_at"] == 12 * DAY
    assert "ends_at" not in memory.promote(seat, 1, "canon", "operator", "his order", 6 * DAY, warrant="he typed it")
    assert memory.demote(seat, 1, "note", "operator", "one incident", 9 * DAY)["ends_at"] == 16 * DAY
    assert memory.learned(seat)[0]["ends_at"] == 16 * DAY
