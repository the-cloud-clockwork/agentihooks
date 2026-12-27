"""The one time restore command: it lists the notes the register retired for a note they are unrelated to, writes
only with --apply, restores each note once with its vector, and answers only the operator or the master."""

import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import DEFAULT, Mock

import pytest

from scripts.gates import Who
from scripts.inbox.seats import SeatError
from scripts.instruction_register.model import Instruction
from scripts.instruction_register.ports import EmbeddingRefusal
from scripts.instruction_register.redis_store import RedisVectorStore
from scripts.swarm import learned_restore
from scripts.swarm.store import RedisStore

pytestmark = pytest.mark.unit

SEAT, OTHER = "eng-1@sw", "ci-1@sw"
WRITER = "engineer@a1b2c3-0001"
UNRELATED, RELATED, SUCCESSOR, BY_HAND, CAPPED = "first", "second", "third", "fourth", "fifth"
REFUSED, AFTER = "refused line", "its successor"
VECTORS = {
    UNRELATED: (3.0, 4.0),
    RELATED: (4.0, 3.0),
    SUCCESSOR: (1.0, 0.0),
    BY_HAND: (0.0, 1.0),
    AFTER: (1.0, 0.0),
}
SUPERSEDED = {"by": WRITER, "reason": "superseded by learned note 3", "at": 30}
CAPPED_SEAT = "rev-1@sw"
LATER_SEAT = "sre-1@sw"
BY_ONE = {"by": WRITER, "reason": "superseded by learned note 1", "at": 5}
BY_SIX = {"by": WRITER, "reason": "superseded by learned note 6", "at": 60}
LEFT_OUT = {**BY_SIX, "reason": "wrongly superseded, not restored, seat at cap", "successor": 6}
CAPPED_ROWS = [
    f"{SEAT}\t1\t3\t0.6000\trestore",
    f"{CAPPED_SEAT}\t1\t6\t0.6000\trestore",
    f"{CAPPED_SEAT}\t3\t6\t0.6000\trestore",
    f"{CAPPED_SEAT}\t5\t6\t0.6000\trestore",
    f"{CAPPED_SEAT}\t4\t6\t0.6000\tleft",
    f"{CAPPED_SEAT}\t2\t6\t0.6000\tleft",
]
STEP_REASON = "unrelated to learned note 3: cosine 0.6000 is under the similarity floor 0.7"


def _note(text: str, at: int, retired: dict[str, Any] | None = None) -> dict[str, Any]:
    note: dict[str, Any] = {"occupant": WRITER, "text": text, "at": at, "maturity": "note"}
    return note | ({} if retired is None else {"retired": retired})


class Embedder:
    """Answers the fixed vector of each text, refuses one line and keeps what it was asked."""

    def __init__(self) -> None:
        self.asked: list[str] = []

    def embed(self, text: str) -> tuple[float, ...]:
        self.asked.append(text)
        if text == REFUSED:
            raise EmbeddingRefusal("instruction embedding refused this line")
        return VECTORS[text]


@pytest.fixture
def embedder(monkeypatch: pytest.MonkeyPatch) -> Embedder:
    found = Embedder()
    monkeypatch.setattr(learned_restore.gateway, "GatewayEmbedder", lambda: found)
    return found


@pytest.fixture
def swarm(monkeypatch: pytest.MonkeyPatch, embedder: Embedder) -> RedisStore:
    from tests.store_double import StoreDouble

    connected = RedisStore(StoreDouble())
    monkeypatch.setattr(learned_restore.store, "connect", lambda: connected)
    monkeypatch.setattr(learned_restore, "Who", SimpleNamespace(from_env=lambda: Who()))
    monkeypatch.setattr(learned_restore, "time", lambda: 9.0)
    monkeypatch.delenv("AGENTIHOOKS_AGENT_NAME", raising=False)
    monkeypatch.delenv("AGENTIHOOKS_INSTRUCTION_REGISTER_SIMILARITY_FLOOR", raising=False)
    monkeypatch.setenv("AGENTIHOOKS_INSTRUCTION_REGISTER_KEY", "configured")
    seats = {
        SEAT: [
            _note(UNRELATED, 10, SUPERSEDED),
            _note(RELATED, 20, SUPERSEDED),
            _note(SUCCESSOR, 30),
            _note(BY_HAND, 40, {"by": "master@a1b2c3-0001", "reason": "superseded by learned note 3", "at": 50}),
            _note(CAPPED, 60, {"by": "cap", "reason": "AGENTIHOOKS_SEAT_LEARNED_CAP=200", "at": 70}),
            _note("sixth", 80, {"by": WRITER, "reason": "superseded by learned note 9", "at": 30}),
            _note("seventh", 90, {"by": WRITER, "reason": "replaced by a better note", "at": 30, "successor": 3}),
        ],
        OTHER: [
            _note(REFUSED, 10, {"by": WRITER, "reason": "superseded by learned note 2", "at": 20}),
            _note(AFTER, 20),
        ],
    }
    connected.memory.redis.sadd(connected.memory.learned_index("sw"), *seats)
    for seat, notes in seats.items():
        for note in notes:
            connected.memory.redis.rpush(connected.memory.key(seat, "learned"), json.dumps(note))
    return connected


def _run_with_refusals(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[list[str], dict[str, Any], list[str]]:
    assert learned_restore.main(list(argv)) == 0
    captured = capsys.readouterr()
    *rows, summary = captured.out.splitlines()
    return rows, json.loads(summary), captured.err.splitlines()


def _run(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[list[str], dict[str, Any]]:
    rows, summary, refusals = _run_with_refusals(capsys, *argv)
    assert refusals == []
    return rows, summary


def _summary(restored: int, refused: int = 0) -> dict[str, Any]:
    counts = {"superseded": 3, "unrelated": 1, "unjudged": 1, "restored": restored, "left": 0, "refused": refused}
    return {"floor": 0.7, **counts, "seats": {SEAT: {"to_restore": 1, "to_leave": 0}}}


@pytest.mark.feature("learned-note-restore")
def test_a_dry_run_lists_the_unrelated_note_and_writes_nothing(
    swarm: RedisStore, embedder: Embedder, capsys: pytest.CaptureFixture[str]
) -> None:
    before = {seat: swarm.memory.learned(seat) for seat in (SEAT, OTHER)}

    rows, summary = _run(capsys, "sw")

    assert rows == [f"{SEAT}\t1\t3\t0.6000\trestore"]
    assert summary == _summary(0)
    assert {seat: swarm.memory.learned(seat) for seat in (SEAT, OTHER)} == before
    assert RedisVectorStore(swarm.memory.redis).references(f"swarm:sw:seat:{SEAT}") == ()
    assert sorted(embedder.asked) == sorted([UNRELATED, RELATED, SUCCESSOR, REFUSED, AFTER])


@pytest.mark.feature("learned-note-restore")
def test_apply_restores_the_unrelated_note_with_its_vector_and_only_it(
    swarm: RedisStore, capsys: pytest.CaptureFixture[str]
) -> None:
    before = swarm.memory.learned(SEAT)

    rows, summary = _run(capsys, "sw", "--apply")

    step = {"by": "operator", "reason": STEP_REASON, "at": 9000, "retired": SUPERSEDED}
    assert rows == [f"{SEAT}\t1\t3\t0.6000\trestore"]
    assert summary == _summary(1)
    restored = _note(UNRELATED, 10) | {"restorations": [step], "ends_at": 9000 + 7 * 86_400_000}
    assert swarm.memory.learned(SEAT) == [restored, *before[1:]]
    assert "retired" in swarm.memory.learned(OTHER)[0]
    store = RedisVectorStore(swarm.memory.redis)
    assert store.references(f"swarm:sw:seat:{SEAT}") == ("1",)
    assert store.nearest(f"swarm:sw:seat:{SEAT}", (3.0, 4.0), 1)[0].instruction == Instruction("1", UNRELATED)


@pytest.mark.feature("learned-note-restore")
def test_a_second_apply_restores_nothing(swarm: RedisStore, capsys: pytest.CaptureFixture[str]) -> None:
    _run(capsys, "sw", "--apply")
    after = swarm.memory.learned(SEAT)

    rows, summary = _run(capsys, "sw", "--apply")

    assert rows == []
    assert summary == {**_summary(0), "superseded": 2, "unrelated": 0, "seats": {}}
    assert swarm.memory.learned(SEAT) == after


def _capped(swarm: RedisStore, monkeypatch: pytest.MonkeyPatch) -> None:
    """A seat with room for two notes below canon and five unrelated superseded notes: one canon, one insight and
    three plain."""
    monkeypatch.setenv("AGENTIHOOKS_SEAT_LEARNED_CAP", "3")
    texts = ["canon line", "note two", "insight three", "note four", "note five"]
    monkeypatch.setitem(VECTORS, "the sixth", (1.0, 0.0))
    for text in texts:
        monkeypatch.setitem(VECTORS, text, (3.0, 4.0))
    notes = [_note(text, 10 * (index + 1), BY_SIX) for index, text in enumerate(texts)]
    notes[0]["maturity"], notes[2]["maturity"] = "canon", "insight"
    swarm.memory.redis.sadd(swarm.memory.learned_index("sw"), CAPPED_SEAT)
    for note in [*notes, _note("the sixth", 60)]:
        swarm.memory.redis.rpush(swarm.memory.key(CAPPED_SEAT, "learned"), json.dumps(note))


def _capped_summary(restored: int, left: int, refused: int = 0) -> dict[str, Any]:
    counts = {"superseded": 8, "unrelated": 6, "unjudged": 1, "restored": restored, "left": left, "refused": refused}
    seats = {SEAT: {"to_restore": 1, "to_leave": 0}, CAPPED_SEAT: {"to_restore": 3, "to_leave": 2}}
    return {"floor": 0.7, **counts, "seats": seats}


@pytest.mark.feature("learned-note-restore")
def test_a_seat_at_its_cap_takes_canon_then_insight_then_the_newest_and_the_rest_stay_retired(
    swarm: RedisStore, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _capped(swarm, monkeypatch)
    before = swarm.memory.learned(CAPPED_SEAT)

    assert _run(capsys, "sw") == (CAPPED_ROWS, _capped_summary(0, 0))
    assert swarm.memory.learned(CAPPED_SEAT) == before
    assert _run(capsys, "sw", "--apply") == (CAPPED_ROWS, _capped_summary(4, 2))

    after = swarm.memory.learned(CAPPED_SEAT)
    assert ["retired" in note for note in after] == [False, True, False, True, False, False]
    assert [after[1]["retired"], after[3]["retired"]] == [LEFT_OUT, LEFT_OUT]
    assert swarm.memory.room(CAPPED_SEAT) == 0
    rows, summary = _run(capsys, "sw", "--apply")
    assert (rows, summary["superseded"], summary["restored"], summary["left"]) == (CAPPED_ROWS[4:], 4, 0, 2)
    assert swarm.memory.learned(CAPPED_SEAT) == after


@pytest.mark.feature("learned-note-restore")
def test_a_left_out_note_is_restored_by_a_later_run_once_its_seat_has_room(
    swarm: RedisStore, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _capped(swarm, monkeypatch)
    _run(capsys, "sw", "--apply")
    swarm.memory.retire(CAPPED_SEAT, 5, "master@a1b2c3-0001", "stale", at=99)

    rows, summary = _run(capsys, "sw", "--apply")

    assert rows == [CAPPED_ROWS[4].replace("left", "restore"), CAPPED_ROWS[5]]
    assert (summary["restored"], summary["left"], summary["refused"]) == (1, 1, 0)
    after = swarm.memory.learned(CAPPED_SEAT)
    assert ("retired" in after[3], after[1]["retired"]) == (False, LEFT_OUT)
    assert after[3]["restorations"][0]["retired"] == LEFT_OUT


@pytest.mark.feature("learned-note-restore")
def test_a_left_out_note_changed_since_it_was_read_is_not_counted(
    swarm: RedisStore, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _capped(swarm, monkeypatch)
    split = learned_restore.split
    changed = _note("note four", 40, {**BY_SIX, "at": 61})

    def racing(*given: Any) -> Any:
        answer = split(*given)
        swarm.memory.redis.lset(swarm.memory.key(CAPPED_SEAT, "learned"), 3, json.dumps(changed))
        return answer

    monkeypatch.setattr(learned_restore, "split", racing)

    refused = [f"{CAPPED_SEAT}\t4\tlearned note 4 changed since it was read"]
    assert _run_with_refusals(capsys, "sw", "--apply") == (CAPPED_ROWS, _capped_summary(4, 1, 1), refused)
    assert swarm.memory.learned(CAPPED_SEAT)[3] == changed


def _later_seat(swarm: RedisStore, *notes: dict[str, Any]) -> None:
    """A seat that sorts after the others: its first note is live and was written by the register's writer at 5."""
    swarm.memory.redis.sadd(swarm.memory.learned_index("sw"), LATER_SEAT)
    for note in (_note(AFTER, 5), *notes):
        swarm.memory.redis.rpush(swarm.memory.key(LATER_SEAT, "learned"), json.dumps(note))


@pytest.mark.feature("learned-note-restore")
def test_a_seat_with_room_after_a_seat_at_its_cap_keeps_the_capped_notes_listed(
    swarm: RedisStore, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _capped(swarm, monkeypatch)
    _later_seat(swarm, _note(UNRELATED, 10, BY_ONE))

    rows, _ = _run(capsys, "sw")

    assert rows == [*CAPPED_ROWS[:4], f"{LATER_SEAT}\t2\t1\t0.6000\trestore", *CAPPED_ROWS[4:]]


@pytest.mark.feature("learned-note-restore")
def test_only_the_registers_own_record_of_a_note_of_the_seat_is_read(
    swarm: RedisStore, capsys: pytest.CaptureFixture[str]
) -> None:
    _later_seat(
        swarm,
        _note(UNRELATED, 10, {**BY_ONE, "reason": "superseded by learned note 0", "at": 20}),
        _note(RELATED, 15, BY_ONE),
        _note(BY_HAND, 16, {**BY_ONE, "by": "master@a1b2c3-0001"}),
        _note(CAPPED, 17, {**BY_ONE, "at": 6}),
        _note(SUCCESSOR, 20),
    )

    rows, summary = _run(capsys, "sw")

    assert rows == [f"{SEAT}\t1\t3\t0.6000\trestore"]
    assert summary == {**_summary(0), "superseded": 4}


@pytest.mark.feature("learned-note-restore")
def test_the_configured_floor_decides_what_is_unrelated(
    swarm: RedisStore, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_INSTRUCTION_REGISTER_SIMILARITY_FLOOR", "0.6")

    rows, summary = _run(capsys, "sw")

    assert rows == []
    assert summary == {**_summary(0), "floor": 0.6, "unrelated": 0, "seats": {}}


@pytest.mark.feature("learned-note-restore")
def test_a_note_changed_since_it_was_read_is_not_counted_as_restored(
    swarm: RedisStore, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    found = learned_restore.unrelated

    def changed(*given: Any) -> Any:
        answer = found(*given)
        key = swarm.memory.key(SEAT, "learned")
        swarm.memory.redis.lset(key, 0, json.dumps(_note(UNRELATED, 10, {**SUPERSEDED, "at": 31})))
        return answer

    monkeypatch.setattr(learned_restore, "unrelated", changed)

    rows, summary, refusals = _run_with_refusals(capsys, "sw", "--apply")

    assert refusals == [f"{SEAT}\t1\tlearned note 1 was retired again since it was read"]

    assert rows == [f"{SEAT}\t1\t3\t0.6000\trestore"]
    assert summary == _summary(0, 1)
    assert swarm.memory.learned(SEAT)[0]["retired"] == {**SUPERSEDED, "at": 31}
    assert RedisVectorStore(swarm.memory.redis).references(f"swarm:sw:seat:{SEAT}") == ()


@pytest.mark.feature("learned-note-restore")
@pytest.mark.parametrize(
    ("caller", "key", "refusal"),
    [
        (WRITER, "configured", "only the operator or the master of the swarm restores learned notes"),
        ("", "", "instruction gateway is not configured"),
    ],
    ids=["an-engineer", "no-gateway"],
)
def test_the_command_refuses_before_it_reads_a_note(
    swarm: RedisStore,
    embedder: Embedder,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    caller: str,
    key: str,
    refusal: str,
) -> None:
    monkeypatch.setattr(learned_restore, "Who", SimpleNamespace(from_env=lambda: Who(name=caller)))
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", caller)
    monkeypatch.setenv("AGENTIHOOKS_INSTRUCTION_REGISTER_KEY", key)

    with pytest.raises(SystemExit) as stopped:
        learned_restore.main(["sw", "--apply"])

    assert stopped.value.code == 2
    assert capsys.readouterr().err.rstrip().endswith(f"\npython -m scripts.swarm.learned_restore: error: {refusal}")
    assert embedder.asked == []
    assert "retired" in swarm.memory.learned(SEAT)[0]


@pytest.mark.feature("learned-note-restore")
def test_a_gateway_that_fails_for_every_text_is_named_once_and_nothing_is_written(
    swarm: RedisStore, embedder: Embedder, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def failing(text: str) -> tuple[float, ...]:
        raise ValueError("instruction embedding request failed")

    monkeypatch.setattr(embedder, "embed", failing)
    before = {seat: swarm.memory.learned(seat) for seat in (SEAT, OTHER)}

    rows, summary, refusals = _run_with_refusals(capsys, "sw", "--apply")

    assert refusals == ["not embedded\t5\tinstruction embedding request failed"]
    assert rows == []
    counts = {"superseded": 3, "unrelated": 0, "unjudged": 3, "restored": 0, "left": 0, "refused": 0}
    assert summary == {"floor": 0.7, **counts, "seats": {}}
    assert {seat: swarm.memory.learned(seat) for seat in (SEAT, OTHER)} == before


@pytest.mark.feature("learned-note-restore")
def test_a_gateway_that_fails_for_one_text_leaves_its_note_unjudged_and_the_run_goes_on(
    swarm: RedisStore, embedder: Embedder, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    answer = embedder.embed

    def failing(text: str) -> tuple[float, ...]:
        if text == RELATED:
            raise ValueError("instruction embedding request failed")
        return answer(text)

    monkeypatch.setattr(embedder, "embed", failing)

    rows, summary, refusals = _run_with_refusals(capsys, "sw", "--apply")

    assert refusals == ["not embedded\t1\tinstruction embedding request failed"]
    assert rows == [f"{SEAT}\t1\t3\t0.6000\trestore"]
    assert summary == {**_summary(1), "unjudged": 2}
    assert ["retired" in note for note in swarm.memory.learned(SEAT)[:2]] == [False, True]


@pytest.mark.feature("learned-note-restore")
def test_a_vector_store_that_fails_for_one_note_names_it_and_the_run_goes_on(
    swarm: RedisStore, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.storage.errors import StoreGone as RedisConnectionError

    _capped(swarm, monkeypatch)
    before = swarm.memory.learned(SEAT)
    real = RedisVectorStore(swarm.memory.redis)
    failing = Mock(wraps=real)
    failing.put.side_effect = [RedisConnectionError("redis down"), DEFAULT, DEFAULT, DEFAULT]
    monkeypatch.setattr(learned_restore, "RedisVectorStore", lambda client: failing)

    rows, summary, refusals = _run_with_refusals(capsys, "sw", "--apply")

    assert refusals == [f"{SEAT}\t1\tredis down"]
    assert (rows, summary) == (CAPPED_ROWS, _capped_summary(3, 2, 1))
    assert swarm.memory.learned(SEAT) == before
    assert real.references(f"swarm:sw:seat:{CAPPED_SEAT}") == ("1", "3", "5")


@pytest.mark.feature("learned-note-restore")
def test_a_seat_write_that_fails_takes_the_vector_back(swarm: RedisStore, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(swarm.memory, "restore", Mock(side_effect=RuntimeError("seat write failed")))

    with pytest.raises(RuntimeError, match="^seat write failed$"):
        learned_restore.main(["sw", "--apply"])

    assert RedisVectorStore(swarm.memory.redis).references(f"swarm:sw:seat:{SEAT}") == ()
    assert "retired" in swarm.memory.learned(SEAT)[0]


@pytest.mark.feature("learned-note-restore")
def test_a_vector_that_redis_will_not_take_back_is_named_and_the_run_goes_on(
    swarm: RedisStore, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.storage.errors import StoreGone as RedisConnectionError

    real = RedisVectorStore(swarm.memory.redis)
    failing = Mock(wraps=real)
    failing.delete.side_effect = RedisConnectionError("redis down")
    monkeypatch.setattr(learned_restore, "RedisVectorStore", lambda client: failing)
    monkeypatch.setattr(swarm.memory, "restore", Mock(side_effect=SeatError("learned note 1 is not retired")))

    rows, summary, refusals = _run_with_refusals(capsys, "sw", "--apply")

    assert refusals == [f"{SEAT}\t1\tlearned note 1 is not retired; its vector stays stored: redis down"]
    assert (rows, summary) == ([f"{SEAT}\t1\t3\t0.6000\trestore"], _summary(0, 1))
    assert real.references(f"swarm:sw:seat:{SEAT}") == ("1",)
    assert "retired" in swarm.memory.learned(SEAT)[0]
