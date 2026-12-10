"""The live check of the seat note age feature over the shipped renderers and over renderers that drop the age, the
mark or both."""

import runpy
from typing import Any

import pytest

from scripts.feature_checks import seat_note_age as check
from scripts.inbox import note_age
from scripts.seat_brief import sources
from scripts.swarm import prompt

pytestmark = pytest.mark.unit

RENDERERS = ("seat_notes", "learned_lines", "label")
HELD = [f"the {renderer} renderer holds the age and the mark" for renderer in RENDERERS]
AGE, MARK = "0 days old", "check before acting"
DROPS = [((AGE,), AGE), ((MARK,), MARK), ((AGE, MARK), f"{AGE} and {MARK}")]
IDS = ["age dropped", "mark dropped", "both dropped"]


def _without(text: str, dropped: tuple[str, ...]) -> str:
    for needle in dropped:
        text = text.replace(needle, "")
    return text


def _lines(capsys: pytest.CaptureFixture[str]) -> list[str]:
    return capsys.readouterr().out.splitlines()


@pytest.mark.feature("seat-note-age")
def test_the_shipped_build_holds_every_renderer(capsys: pytest.CaptureFixture[str]) -> None:
    assert check.main() == 0
    assert _lines(capsys) == HELD


@pytest.mark.feature("seat-note-age")
@pytest.mark.parametrize("dropped,what", DROPS, ids=IDS)
def test_a_seat_brief_renderer_that_drops_the_age_or_the_mark_fails_by_name(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], dropped: tuple[str, ...], what: str
) -> None:
    real = sources.seat_notes

    def seat_notes(notes: list[dict[str, Any]], seat: str, now: int) -> sources.Learned:
        learned = real(notes, seat, now)
        return sources.Learned(
            canon=tuple(_without(line, dropped) for line in learned.canon),
            own=tuple(_without(line, dropped) for line in learned.own),
            data=learned.data,
        )

    monkeypatch.setattr(sources, "seat_notes", seat_notes)

    assert check.main() == 1
    assert _lines(capsys) == [f"FAIL: the seat_notes renderer lacks {what}", *HELD[1:]]


@pytest.mark.feature("seat-note-age")
@pytest.mark.parametrize("dropped,what", DROPS, ids=IDS)
def test_a_priming_renderer_that_drops_the_age_or_the_mark_fails_by_name(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], dropped: tuple[str, ...], what: str
) -> None:
    real = prompt.learned_lines

    def learned_lines(learned: list[dict[str, Any]], now: int) -> list[str]:
        return [_without(line, dropped) for line in real(learned, now)]

    monkeypatch.setattr(prompt, "learned_lines", learned_lines)

    assert check.main() == 1
    assert _lines(capsys) == [HELD[0], f"FAIL: the learned_lines renderer lacks {what}", HELD[2]]


@pytest.mark.feature("seat-note-age")
@pytest.mark.parametrize("dropped,what", DROPS, ids=IDS)
def test_a_label_that_drops_the_age_or_the_mark_fails_every_renderer(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], dropped: tuple[str, ...], what: str
) -> None:
    real = note_age.label

    def label(note: dict[str, Any], now: int) -> str:
        return _without(real(note, now), dropped)

    monkeypatch.setattr(note_age, "label", label)

    assert check.main() == 1
    assert _lines(capsys) == [f"FAIL: the {renderer} renderer lacks {what}" for renderer in RENDERERS]


@pytest.mark.feature("seat-note-age")
@pytest.mark.parametrize("dropped,status", [((), 0), ((MARK,), 1)], ids=["shipped", "mark dropped"])
def test_run_as_a_program_the_check_exits_with_its_status(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], dropped: tuple[str, ...], status: int
) -> None:
    real = note_age.label

    def label(note: dict[str, Any], now: int) -> str:
        return _without(real(note, now), dropped)

    monkeypatch.setattr(note_age, "label", label)

    with pytest.raises(SystemExit) as stopped:
        runpy.run_path(str(check.__file__), run_name="__main__")

    assert stopped.value.code == status
    assert _lines(capsys) == (
        [f"FAIL: the {renderer} renderer lacks {MARK}" for renderer in RENDERERS] if dropped else HELD
    )
