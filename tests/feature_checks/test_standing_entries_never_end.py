"""The fresh session check of the standing entries fails once a date ends a note, a rule or a focus row, or a pass
that ends a culture line comes back; and the modules that keep them write no end date."""

import ast
from pathlib import Path
from typing import Any

import pytest

from scripts.feature_checks import standing_entries_never_end as check
from scripts.inbox import seats
from scripts.instruction_register import operator_rules
from scripts.swarm import fresh_proof
from scripts.swarm_ledger import ledger_freezes
from scripts.tick.steps import instruction_expiry

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
NINTH_OF_JANUARY_MS = 1_799_452_800_000
END_KEYS = {"ends_at", "renewed_at", "forced", "ttl_ms", "ttl"}
KEEPERS = (
    "scripts/inbox/seats.py",
    "scripts/inbox/note_age.py",
    "scripts/instruction_register/operator_rules.py",
    "scripts/swarm/instruction_cli.py",
    "scripts/swarm/learned_cli.py",
    "scripts/swarm/ledger_client.py",
    "scripts/swarm_ledger/ledger_freezes.py",
    "scripts/tick/steps/freeze_expiry.py",
    "scripts/tick/steps/instruction_expiry.py",
)


def _written_keys(source: str) -> set[str]:
    """Every text key the source writes: a key of a dict it builds, a key it assigns, a keyword it passes or a field
    it declares."""
    found: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Dict):
            found.update(key.value for key in node.keys if isinstance(key, ast.Constant) and isinstance(key.value, str))
        elif isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Store):
            if isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, str):
                found.add(node.slice.value)
        elif isinstance(node, ast.keyword) and node.arg:
            found.add(node.arg)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            found.add(node.target.id)
    return found


@pytest.mark.feature("standing-entries-never-end")
def test_the_check_is_registered_and_passes_with_the_clock_years_ahead() -> None:
    assert fresh_proof.CHECKS["standing-entries-never-end"] is check.holds
    assert check.AHEAD_MS > NINTH_OF_JANUARY_MS + 4 * 365 * check.DAY_MS
    assert check.holds()
    assert check.report()["holds"] is True


@pytest.mark.feature("standing-entries-never-end")
def test_the_check_fails_once_a_date_retires_a_note_at_read_time(monkeypatch: pytest.MonkeyPatch) -> None:
    learned = seats.SeatMemory.learned

    def ended_by_age(self: seats.SeatMemory, address: str) -> list[dict[str, Any]]:
        return [
            {**note, "retired": {"by": seats.TTL}} if "ends_at" in note else note for note in learned(self, address)
        ]

    monkeypatch.setattr(seats.SeatMemory, "learned", ended_by_age)
    assert check.notes()["live"] == []
    assert not check.holds()


@pytest.mark.feature("standing-entries-never-end")
def test_the_check_fails_once_the_pass_retires_a_note_by_its_age(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(seats, "_due", lambda notes, cap: any(note.get("at") == 0 for note in notes))
    assert check.notes()["retired_by_the_pass"] != {}
    assert not check.holds()


@pytest.mark.feature("standing-entries-never-end")
@pytest.mark.parametrize(("owner", "name"), [(seats.SwarmCulture, "expire"), (instruction_expiry, "_culture")])
def test_the_check_fails_once_a_pass_that_ends_a_culture_line_is_back(
    monkeypatch: pytest.MonkeyPatch, owner: Any, name: str
) -> None:
    monkeypatch.setattr(owner, name, lambda *args: [], raising=False)
    assert not check.holds()


@pytest.mark.feature("standing-entries-never-end")
def test_the_check_fails_once_a_date_ends_a_rule_of_the_register(monkeypatch: pytest.MonkeyPatch) -> None:
    lapsed = operator_rules.lapsed

    def ended_by_date(bundle: Path | None) -> operator_rules.Lapsed:
        found = lapsed(bundle)
        return operator_rules.Lapsed(("old", *found.ids), found.words, found.kept[1:])

    monkeypatch.setattr(operator_rules, "lapsed", ended_by_date)
    assert check.rules() == {"retired": ["old", "retired"], "kept": 1}
    assert not check.holds()


@pytest.mark.feature("standing-entries-never-end")
def test_the_check_fails_once_an_old_end_takes_a_focus_row_out(monkeypatch: pytest.MonkeyPatch) -> None:
    def ended_by_date(row: dict[str, Any], now: int) -> bool:
        return row["verb"] != ledger_freezes.FOCUS or row.get("ends_at", now + 1) <= now

    monkeypatch.setattr(ledger_freezes, "ended", ended_by_date)
    assert check.focus()["focus_rows_ended"] == ["plans/a"]
    assert not check.holds()


@pytest.mark.feature("standing-entries-never-end")
def test_the_check_fails_once_a_stored_freeze_row_no_longer_leaves(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ledger_freezes, "ended", lambda row, now: False)
    assert not check.holds()


@pytest.mark.feature("standing-entries-never-end")
@pytest.mark.parametrize("keeper", KEEPERS)
def test_the_modules_that_keep_standing_entries_write_no_end_date(keeper: str) -> None:
    assert _written_keys((ROOT / keeper).read_text()) & END_KEYS == set()


@pytest.mark.feature("standing-entries-never-end")
def test_the_scan_for_end_dates_finds_each_way_of_writing_one() -> None:
    written = _written_keys(
        'entry = {"ends_at": 1}\nentry["renewed_at"] = 2\nsend(ttl_ms=3)\nclass Words:\n    ttl: int = 0\n'
        'kept = {name: value for name, value in entry.items() if name != "forced"}\n'
    )
    assert written & END_KEYS == {"ends_at", "renewed_at", "ttl_ms", "ttl"}
