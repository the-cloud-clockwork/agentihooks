from types import SimpleNamespace

import pytest

from scripts.inbox import note_age

DAY = note_age.DAY_MS


@pytest.mark.feature("seat-note-age")
def test_a_note_with_no_at_has_no_age() -> None:
    assert note_age.age({"text": "x"}, 100) == ""


@pytest.mark.feature("seat-note-age")
def test_a_note_with_a_non_integer_at_has_no_age() -> None:
    assert note_age.age({"text": "x", "at": "10"}, 100) == ""


@pytest.mark.feature("seat-note-age")
def test_a_note_as_old_as_the_clock_is_zero_days_old() -> None:
    assert note_age.age({"at": 0}, 0) == "0 days old"


@pytest.mark.feature("seat-note-age")
def test_exactly_one_day_reads_as_one_day_old() -> None:
    assert note_age.age({"at": 0}, DAY) == "1 day old"


@pytest.mark.feature("seat-note-age")
def test_exactly_two_days_reads_as_two_days_old() -> None:
    assert note_age.age({"at": 0}, 2 * DAY) == "2 days old"


@pytest.mark.feature("seat-note-age")
def test_a_clock_before_the_note_reads_as_zero_days_old() -> None:
    assert note_age.age({"at": 1_000}, 0) == "0 days old"


@pytest.mark.feature("seat-note-age")
def test_exactly_fourteen_days_is_not_marked() -> None:
    assert note_age.age({"at": 0}, 14 * DAY) == "14 days old"


@pytest.mark.feature("seat-note-age")
def test_fourteen_days_plus_one_millisecond_is_marked() -> None:
    assert note_age.age({"at": 0}, 14 * DAY + 1) == "14 days old, check before acting"


@pytest.mark.feature("seat-note-age")
def test_fifteen_days_is_marked() -> None:
    assert note_age.age({"at": 0}, 15 * DAY) == "15 days old, check before acting"


@pytest.mark.feature("seat-note-age")
def test_label_with_a_time_appends_the_age() -> None:
    assert note_age.label({"maturity": "canon", "at": 0}, 15 * DAY) == "canon, 15 days old, check before acting"


@pytest.mark.feature("seat-note-age")
def test_label_with_no_time_is_the_bare_maturity() -> None:
    assert note_age.label({"maturity": "note"}, 0) == "note"


@pytest.mark.feature("seat-note-age")
def test_now_ms_reads_the_wall_clock_in_milliseconds(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(note_age, "time", SimpleNamespace(time=lambda: 12.5))
    assert note_age.now_ms() == 12_500
