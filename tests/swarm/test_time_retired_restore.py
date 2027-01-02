"""Unit tests for scripts.swarm.time_retired_restore: the one time command that brings back learned seat notes
the tick once retired only because a time to live ran out, leaving every other retirement untouched."""

import json
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.gates import Who
from scripts.inbox.seats import TTL
from scripts.swarm import time_retired_restore
from scripts.swarm.store import RedisStore

pytestmark = pytest.mark.unit

SLUG = "sw"
SEAT = "eng-1@sw"
CAPPED_SEAT = "rev-1@sw"
WRITER = "engineer@a1b2c3-0001"

CANON_TTL = {"by": TTL, "reason": "ttl ran out", "at": 100}
CANON_REPLACED = {"by": TTL, "reason": "ttl ran out", "at": 105}
CAP_OTHER = {"by": "cap", "reason": "AGENTIHOOKS_SEAT_LEARNED_CAP=200", "at": 110}
PERSON_OTHER = {"by": "master@a1b2c3-0001", "reason": "stale", "at": 120}
REGISTER_OTHER = {"by": WRITER, "reason": "superseded by learned note 2", "at": 130}

CAP_CANON_TTL = {"by": TTL, "reason": "ttl ran out", "at": 1000}
CAP_TTL2 = {"by": TTL, "reason": "ttl ran out", "at": 1001}
CAP_TTL3 = {"by": TTL, "reason": "ttl ran out", "at": 1002}
CAP_TTL4 = {"by": TTL, "reason": "ttl ran out", "at": 1003}


def _note(
    text: str, at: int, maturity: str = "note", retired: dict[str, Any] | None = None, **extra: Any
) -> dict[str, Any]:
    note: dict[str, Any] = {"occupant": WRITER, "text": text, "at": at, "maturity": maturity, **extra}
    if retired is not None:
        note["retired"] = retired
    return note


def _seed(store: RedisStore, seat: str, notes: list[dict[str, Any]]) -> None:
    store.redis.sadd(store.memory.learned_index(SLUG), seat)
    for note in notes:
        store.redis.rpush(store.memory.key(seat, "learned"), json.dumps(note))


def _capped(store: RedisStore) -> None:
    """A seat with room for two notes below canon and three below canon retired by the bygone time to live, plus a
    live one that already occupies one of its places."""
    _seed(
        store,
        CAPPED_SEAT,
        [
            _note("canon order", 10, "canon", CAP_CANON_TTL),
            _note("note two", 20, "note", CAP_TTL2),
            _note("note three", 30, "note", CAP_TTL3),
            _note("note four", 40, "note", CAP_TTL4),
            _note("note five", 50, "note"),
        ],
    )


def _run(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[list[str], dict[str, Any]]:
    assert time_retired_restore.main(list(argv)) == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    *rows, summary = captured.out.splitlines()
    return rows, json.loads(summary)


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> RedisStore:
    from scripts.instruction_register import note_index_job
    from tests.store_double import StoreDouble

    monkeypatch.setattr(note_index_job, "start", lambda slug, environ: False)
    connected = RedisStore(StoreDouble())
    monkeypatch.setattr(time_retired_restore.store, "connect", lambda: connected)
    monkeypatch.setattr(time_retired_restore, "Who", SimpleNamespace(from_env=lambda: Who()))
    monkeypatch.setattr(time_retired_restore, "time", lambda: 9.0)
    monkeypatch.delenv("AGENTIHOOKS_AGENT_NAME", raising=False)
    monkeypatch.setenv("AGENTIHOOKS_SEAT_LEARNED_CAP", "3")
    _seed(
        connected,
        SEAT,
        [
            _note("canon lesson", 10, "canon", CANON_TTL, ends_at=999999999, renewed_at=5000),
            _note("canon replaced", 20, "canon", CANON_REPLACED),
            _note("cap retired note", 30, "note", CAP_OTHER),
            _note("person retired note", 40, "note", PERSON_OTHER),
            _note("register retired note", 50, "note", REGISTER_OTHER),
            _note("live note", 60, "note"),
        ],
    )
    return connected


@pytest.mark.feature("standing-entries-never-end")
def test_a_dry_run_lists_every_note_retired_by_the_bygone_time_to_live_and_writes_nothing(
    store: RedisStore, capsys: pytest.CaptureFixture[str]
) -> None:
    before = store.memory.learned(SEAT)

    rows, summary = _run(capsys, SLUG)

    assert rows == [f"{SEAT}\t1\tcanon\trestore", f"{SEAT}\t2\tcanon\trestore"]
    assert summary == {"canon_restored": 0, "canon_replaced": 0, "restored": 0, "left": 0}
    assert store.memory.learned(SEAT) == before


@pytest.mark.feature("standing-entries-never-end")
def test_apply_restores_a_canon_note_keeping_its_original_writing_time_and_a_restoration_step(
    store: RedisStore, capsys: pytest.CaptureFixture[str]
) -> None:
    _run(capsys, SLUG, "--apply")

    entry = store.memory.learned(SEAT)[0]
    step = {"by": "operator", "reason": time_retired_restore.REASON, "at": 9000, "retired": CANON_TTL}
    assert entry == {
        "occupant": WRITER,
        "text": "canon lesson",
        "at": 10,
        "maturity": "canon",
        "restorations": [step],
    }
    assert "ends_at" not in entry
    assert "renewed_at" not in entry
    assert "forced" not in entry


@pytest.mark.feature("standing-entries-never-end")
def test_replaced_keeps_a_canon_note_retired_with_its_record_rewritten_to_the_caller_and_reason(
    store: RedisStore, capsys: pytest.CaptureFixture[str]
) -> None:
    rows, _ = _run(capsys, SLUG, "--apply", "--replaced", f"{SEAT}:2=no longer needed")

    assert f"{SEAT}\t2\tcanon\treplaced" in rows
    entry = store.memory.learned(SEAT)[1]
    assert entry == {
        "occupant": WRITER,
        "text": "canon replaced",
        "at": 20,
        "maturity": "canon",
        "retired": {"by": "operator", "reason": "no longer needed", "at": 9000},
    }


@pytest.mark.feature("standing-entries-never-end")
def test_below_canon_the_newest_notes_restore_first_until_the_seats_room_runs_out(
    store: RedisStore, capsys: pytest.CaptureFixture[str]
) -> None:
    _capped(store)

    rows, _ = _run(capsys, SLUG, "--apply")

    assert [row for row in rows if row.startswith(CAPPED_SEAT)] == [
        f"{CAPPED_SEAT}\t1\tcanon\trestore",
        f"{CAPPED_SEAT}\t4\tnote\trestore",
        f"{CAPPED_SEAT}\t3\tnote\trestore",
        f"{CAPPED_SEAT}\t2\tnote\tleft",
    ]
    after = store.memory.learned(CAPPED_SEAT)
    assert ["retired" in note for note in after] == [False, True, False, False, False]
    left_record = after[1]["retired"]
    assert (left_record["by"], left_record["reason"], left_record["at"]) == (
        "cap",
        time_retired_restore.CAP_REASON,
        9000,
    )


@pytest.mark.feature("standing-entries-never-end")
def test_a_note_retired_for_another_cause_is_never_touched(
    store: RedisStore, capsys: pytest.CaptureFixture[str]
) -> None:
    rows, _ = _run(capsys, SLUG, "--apply")

    assert not any(
        row.startswith(f"{SEAT}\t3") or row.startswith(f"{SEAT}\t4") or row.startswith(f"{SEAT}\t5") for row in rows
    )
    after = store.memory.learned(SEAT)
    assert after[2]["retired"] == CAP_OTHER
    assert after[3]["retired"] == PERSON_OTHER
    assert after[4]["retired"] == REGISTER_OTHER


@pytest.mark.feature("standing-entries-never-end")
def test_a_second_apply_run_restores_nothing_more(store: RedisStore, capsys: pytest.CaptureFixture[str]) -> None:
    _capped(store)
    _run(capsys, SLUG, "--apply")
    after_first = {SEAT: store.memory.learned(SEAT), CAPPED_SEAT: store.memory.learned(CAPPED_SEAT)}

    rows, summary = _run(capsys, SLUG, "--apply")

    assert rows == []
    assert summary == {"canon_restored": 0, "canon_replaced": 0, "restored": 0, "left": 0}
    assert {SEAT: store.memory.learned(SEAT), CAPPED_SEAT: store.memory.learned(CAPPED_SEAT)} == after_first


@pytest.mark.feature("standing-entries-never-end")
def test_only_the_operator_or_master_may_run_it_and_is_refused_before_any_note_is_read(
    store: RedisStore, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(time_retired_restore, "Who", SimpleNamespace(from_env=lambda: Who(name=WRITER)))
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", WRITER)
    before = store.memory.learned(SEAT)

    with pytest.raises(SystemExit) as stopped:
        time_retired_restore.main([SLUG, "--apply"])

    assert stopped.value.code == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.rstrip().endswith(
        f"\npython -m scripts.swarm.time_retired_restore: error: {time_retired_restore.ONLY}"
    )
    assert store.memory.learned(SEAT) == before


@pytest.mark.feature("standing-entries-never-end")
def test_a_malformed_replaced_value_is_refused_with_the_modules_own_message(
    store: RedisStore, capsys: pytest.CaptureFixture[str]
) -> None:
    before = store.memory.learned(SEAT)

    with pytest.raises(SystemExit) as stopped:
        time_retired_restore.main([SLUG, "--apply", "--replaced", "badvalue"])

    assert stopped.value.code == 2
    message = time_retired_restore.REPLACED_USAGE.format(raw="badvalue")
    assert (
        capsys.readouterr().err.rstrip().endswith(f"\npython -m scripts.swarm.time_retired_restore: error: {message}")
    )
    assert store.memory.learned(SEAT) == before


@pytest.mark.feature("standing-entries-never-end")
def test_a_replaced_value_naming_a_note_not_retired_by_time_is_refused(
    store: RedisStore, capsys: pytest.CaptureFixture[str]
) -> None:
    before = store.memory.learned(SEAT)

    with pytest.raises(SystemExit) as stopped:
        time_retired_restore.main([SLUG, "--apply", "--replaced", f"{SEAT}:3=because"])

    assert stopped.value.code == 2
    message = time_retired_restore.UNKNOWN_REPLACED.format(targets=f"{SEAT}:3")
    assert (
        capsys.readouterr().err.rstrip().endswith(f"\npython -m scripts.swarm.time_retired_restore: error: {message}")
    )
    assert store.memory.learned(SEAT) == before


@pytest.mark.feature("standing-entries-never-end")
def test_the_last_printed_line_carries_the_four_counts(store: RedisStore, capsys: pytest.CaptureFixture[str]) -> None:
    _capped(store)

    rows, summary = _run(capsys, SLUG, "--apply", "--replaced", f"{SEAT}:2=no longer needed")

    assert rows == [
        f"{SEAT}\t2\tcanon\treplaced",
        f"{SEAT}\t1\tcanon\trestore",
        f"{CAPPED_SEAT}\t1\tcanon\trestore",
        f"{CAPPED_SEAT}\t4\tnote\trestore",
        f"{CAPPED_SEAT}\t3\tnote\trestore",
        f"{CAPPED_SEAT}\t2\tnote\tleft",
    ]
    assert summary == {"canon_restored": 2, "canon_replaced": 1, "restored": 2, "left": 1}


@pytest.mark.feature("standing-entries-never-end")
def test_a_restored_note_stays_live_through_expire_and_prune_ten_years_later(store: RedisStore) -> None:
    ten_years_ms = 10 * 365 * 86_400_000
    _capped(store)
    assert time_retired_restore.main([SLUG, "--apply"]) == 0

    assert store.memory.expire(SLUG, ten_years_ms) == {}
    store.memory.prune(SLUG, ten_years_ms)

    after = store.memory.learned(CAPPED_SEAT)
    assert "retired" not in after[2]
    assert "retired" not in after[3]


@pytest.mark.feature("note-write-bounded-index")
def test_restoring_time_retired_notes_starts_the_independent_fill(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.instruction_register import note_index_job

    started: list[str] = []
    monkeypatch.setattr(note_index_job, "start", lambda slug, environ: started.append(slug))
    _run(capsys, SLUG)
    assert started == []
    _run(capsys, SLUG, "--apply")
    assert started == [SLUG]
    assert "retired" not in store.memory.learned(SEAT)[0]
