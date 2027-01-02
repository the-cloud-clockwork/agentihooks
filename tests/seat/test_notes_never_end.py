"""The operator's order of 2 January 2027: only enforcements have a time to live. Canon notes, notes below canon
and culture lines never end by age; the seat's learned cap is the only limit left on notes below canon."""

import json
from importlib import import_module
from typing import Any, cast

import pytest

from scripts.inbox.seats import SeatMemory, SwarmCulture
from tests.swarm.test_cli import env as env

TEN_YEARS_MS = 10 * 365 * 86_400_000
CULTURE_TEXT = "# Culture\n\n- keep shipping\n- review twice\n"


@pytest.mark.feature("standing-entries-never-end")
def test_a_canon_note_with_an_old_renewal_and_end_is_never_retired(env: tuple[Any, Any, Any]) -> None:
    store, _, _ = env
    memory: SeatMemory = store.memory
    seat = "master@sw"
    old = {
        "occupant": "master",
        "text": "old order",
        "at": 0,
        "maturity": "canon",
        "renewed_at": 0,
        "ends_at": 7 * 86_400_000,
    }
    store.redis.rpush(memory.key(seat, "learned"), json.dumps(old))
    store.redis.sadd(memory.learned_index("sw"), seat)

    assert memory.learned(seat) == [old]
    assert [note["text"] for note in memory.scoped("sw", seat)] == ["old order"]
    assert memory.expire("sw", TEN_YEARS_MS) == {}
    assert "retired" not in memory.learned(seat)[0]


@pytest.mark.feature("standing-entries-never-end")
def test_an_old_note_below_canon_stays_live_and_a_new_one_carries_no_end(env: tuple[Any, Any, Any]) -> None:
    store, _, _ = env
    memory: SeatMemory = store.memory
    seat = "eng-1@sw"
    old = {"occupant": "a", "text": "old note", "at": 0, "maturity": "note", "ends_at": 7 * 86_400_000}
    store.redis.rpush(memory.key(seat, "learned"), json.dumps(old))
    store.redis.sadd(memory.learned_index("sw"), seat)

    assert memory.expire("sw", TEN_YEARS_MS) == {}
    assert "retired" not in memory.learned(seat)[0]

    memory.learn(seat, "b", "new note", TEN_YEARS_MS)

    assert "ends_at" not in memory.learned(seat)[1]


@pytest.mark.feature("standing-entries-never-end")
def test_the_count_limit_still_retires_the_oldest_note_by_cap(
    env: tuple[Any, Any, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    store, _, _ = env
    memory: SeatMemory = store.memory
    seat = "eng-1@sw"
    monkeypatch.setenv("AGENTIHOOKS_SEAT_LEARNED_CAP", "2")
    rows = [{"occupant": "a", "text": str(index), "at": index, "maturity": "note"} for index in range(3)]
    store.redis.rpush(memory.key(seat, "learned"), *(json.dumps(row) for row in rows))
    store.redis.sadd(memory.learned_index("sw"), seat)

    assert memory.expire("sw", TEN_YEARS_MS) == {seat: 1}
    notes = memory.learned(seat)
    assert notes[0]["retired"]["by"] == "cap"
    assert all("retired" not in note for note in notes[1:])


@pytest.mark.feature("standing-entries-never-end")
def test_culture_lines_with_an_old_end_or_none_all_stay_and_expire_is_gone() -> None:
    from tests.store_double import StoreDouble

    culture = SwarmCulture(StoreDouble())
    culture.set("probe", CULTURE_TEXT)
    culture.redis.hset(culture.dates_key("probe"), "- review twice", json.dumps({"at": 0, "ends_at": 1}))

    assert not hasattr(SwarmCulture, "expire")
    assert culture.get("probe") == CULTURE_TEXT
    fresh = json.loads(culture.redis.hget(culture.dates_key("probe"), "- keep shipping"))
    assert "at" in fresh and "ends_at" not in fresh


@pytest.mark.feature("standing-entries-never-end")
def test_the_instruction_expiry_step_never_ends_a_culture_line_or_ages_out_a_note(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.swarm import cli
    from scripts.tick import registry
    from scripts.tick.adapters.fakes import FakeCoordination, fake_tools
    from scripts.tick.deadline import Deadline

    monkeypatch.setattr(cli, "now_ms", lambda: TEN_YEARS_MS)
    import_module("scripts.tick.steps.instruction_expiry")
    step: Any = next(item for item in registry.steps() if item.name == "instruction expiry")
    tools = fake_tools()
    coordination = cast(FakeCoordination, tools.coordination)
    coordination.answers.update({"store:memory.expire": {"eng-1@sw": 2}})
    values = {
        "tools": tools.for_effects(frozenset({"coordination", "host"})),
        "deadline": Deadline.after(5),
        "slug": "sw",
        "box": {},
    }
    lines = step.call(import_module("scripts.swarm.tick"), values.__getitem__)

    assert lines == ["retired 2 seat notes by cap"]
    assert [call.args[0] for call in coordination.calls] == ["memory.expire"]
