"""The live check of the seat note age feature over the shipped renderers and over a renderer with its age dropped."""

import pytest

from scripts.feature_checks import seat_note_age as check

pytestmark = pytest.mark.unit

HELD = [
    "the seat_notes renderer holds the age and the mark",
    "the learned_lines renderer holds the age and the mark",
    "the label renderer holds the age and the mark",
]


@pytest.mark.feature("seat-note-age")
def test_the_shipped_build_holds_every_renderer(capsys: pytest.CaptureFixture[str]) -> None:
    assert check.main() == 0
    assert capsys.readouterr().out.splitlines() == HELD


@pytest.mark.feature("seat-note-age")
def test_a_renderer_with_the_age_dropped_fails_by_name(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(
        check.prompt, "learned_lines", lambda learned, now: [f"- {n['maturity']}: {n['text']}" for n in learned]
    )

    assert check.main() == 1

    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == HELD[0]
    assert lines[1].startswith("FAIL: the learned_lines renderer lacks")
    assert lines[2] == HELD[2]
