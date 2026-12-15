"""Restoring a retired learned note in the seat memory: the retired record goes, the step that undid it stays, and a
note that is live, or was retired again since it was read, is refused with nothing written."""

from typing import Any

import pytest

from scripts.inbox.seats import SeatError, SeatMemory
from scripts.instruction_register.swarm_sources import NoteSource

SEAT = "eng-1@rig"
OLD = "old lesson because it held"
NEW = "new lesson because it holds"


@pytest.fixture
def memory(monkeypatch: pytest.MonkeyPatch) -> SeatMemory:
    import fakeredis

    monkeypatch.delenv("AGENTIHOOKS_INSTRUCTION_REGISTER_KEY", raising=False)
    return SeatMemory(fakeredis.FakeRedis(decode_responses=True))


def _superseded(memory: SeatMemory) -> dict[str, Any]:
    memory.learn(SEAT, "engineer@rig-1", OLD, at=1)
    memory.learn(SEAT, "engineer@rig-2", NEW, at=2)
    record: dict[str, Any] = memory.retire(
        SEAT, 1, "engineer@rig-2", "superseded by learned note 2", at=2, successor=2
    )["retired"]
    return record


@pytest.mark.feature("learned-note-restore")
def test_restore_clears_the_record_and_keeps_the_step_that_undid_it(memory: SeatMemory) -> None:
    record = _superseded(memory)

    entry = memory.restore(SEAT, 1, "operator", "unrelated to learned note 2", 9, record)

    step = {"by": "operator", "reason": "unrelated to learned note 2", "at": 9, "retired": record}
    assert entry == {
        "occupant": "engineer@rig-1",
        "text": OLD,
        "at": 1,
        "maturity": "note",
        "ends_at": 9 + 7 * 86_400_000,
        "restorations": [step],
    }
    assert memory.learned(SEAT)[0] == entry
    assert [note["number"] for note in memory.scoped("rig", SEAT)] == [1, 2]
    assert memory.scoped("rig", SEAT, retired=True) == []
    assert [item.ref for item in NoteSource(memory, SEAT).entries("")] == ["1", "2"]


@pytest.mark.feature("learned-note-restore")
def test_a_second_restoration_keeps_the_first_step(memory: SeatMemory) -> None:
    first = _superseded(memory)
    memory.restore(SEAT, 1, "operator", "first", 9, first)
    second: dict[str, Any] = memory.retire(SEAT, 1, "master@rig-1", "stale", at=10)["retired"]

    entry = memory.restore(SEAT, 1, "operator", "second", 11, second)

    assert entry["restorations"] == [
        {"by": "operator", "reason": "first", "at": 9, "retired": first},
        {"by": "operator", "reason": "second", "at": 11, "retired": second},
    ]
    assert "retired" not in memory.learned(SEAT)[0]


@pytest.mark.feature("learned-note-restore")
def test_a_restored_old_note_stays_live_through_the_expiry_prune(memory: SeatMemory) -> None:
    record = _superseded(memory)
    now = 30 * 86_400_000

    memory.restore(SEAT, 1, "operator", "still holds", now, record)
    memory.prune("rig", now + 600_000, ended=True)

    assert "retired" not in memory.learned(SEAT)[0]
    assert memory.learned(SEAT)[0]["ends_at"] == now + 7 * 86_400_000


@pytest.mark.feature("learned-note-restore")
@pytest.mark.parametrize(
    ("number", "changed", "reason", "refusal"),
    [
        (2, False, "unrelated", "learned note 2 is not retired"),
        (1, True, "unrelated", "learned note 1 was retired again since it was read"),
        (1, False, "  ", "a restoration needs a reason"),
    ],
    ids=["live-note", "changed-record", "blank-reason"],
)
def test_restore_refuses_and_writes_nothing(
    memory: SeatMemory, number: int, changed: bool, reason: str, refusal: str
) -> None:
    record = _superseded(memory)
    given = {**record, "at": 99} if changed else record
    before = memory.learned(SEAT)

    with pytest.raises(SeatError, match=f"^{refusal}$"):
        memory.restore(SEAT, number, "operator", reason, 9, given)

    assert memory.learned(SEAT) == before


@pytest.mark.feature("learned-note-restore")
def test_rerecord_replaces_the_record_and_keeps_the_note_retired(memory: SeatMemory) -> None:
    record = _superseded(memory)
    replaced = {**record, "reason": "wrongly superseded, not restored, seat at cap"}

    entry = memory.rerecord(SEAT, 1, record, replaced)

    assert entry == {
        "occupant": "engineer@rig-1",
        "text": OLD,
        "at": 1,
        "maturity": "note",
        "ends_at": 1 + 7 * 86_400_000,
        "retired": replaced,
    }
    assert memory.learned(SEAT)[0] == entry
    assert [note["number"] for note in memory.scoped("rig", SEAT, retired=True)] == [1]


@pytest.mark.feature("learned-note-restore")
@pytest.mark.parametrize("number", [1, 2], ids=["changed-record", "live-note"])
def test_rerecord_refuses_a_note_that_changed_and_writes_nothing(memory: SeatMemory, number: int) -> None:
    record = _superseded(memory)
    before = memory.learned(SEAT)

    with pytest.raises(SeatError, match=f"^learned note {number} changed since it was read$"):
        memory.rerecord(SEAT, number, {**record, "at": 99}, {**record, "reason": "other"})

    assert memory.learned(SEAT) == before


@pytest.mark.feature("learned-note-restore")
@pytest.mark.parametrize(("cap", "room"), [("5", 3), ("2", 0), ("1", 0)], ids=["under", "at", "over"])
def test_room_counts_the_live_notes_below_canon_against_the_cap(
    memory: SeatMemory, monkeypatch: pytest.MonkeyPatch, cap: str, room: int
) -> None:
    _superseded(memory)
    memory.learn(SEAT, "engineer@rig-3", "third lesson because it holds", at=3)
    memory.learn(SEAT, "master@rig-1", "an order because he typed it", at=4, maturity="canon", warrant="he typed it")
    monkeypatch.setenv("AGENTIHOOKS_SEAT_LEARNED_CAP", cap)

    assert memory.room(SEAT) == room
