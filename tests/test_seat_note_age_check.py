"""The live check of the seat note age feature over the shipped renderers and over renderers that drop the age, the
mark or both, or mark a fresh note."""

import runpy
from typing import Any

import pytest

from scripts.feature_checks import seat_note_age as check
from scripts.inbox import note_age
from scripts.seat_brief import sources
from scripts.swarm import prompt

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("mcp-sdk")]

RENDERERS = ("seat_notes", "learned_lines", "seat_text", "label")
HELD = [f"the {renderer} renderer holds the age and the mark" for renderer in RENDERERS]
AGE, MARK = "0 days old", "check before acting"
FRESH, STALE = "the fresh note's unmarked age", "the stale note's marked age"
DROPS = [((AGE,), FRESH), ((MARK,), STALE), ((AGE, MARK), f"{FRESH} and {STALE}")]
IDS = ["age dropped", "mark dropped", "both dropped"]


def _without(text: str, dropped: tuple[str, ...]) -> str:
    for needle in dropped:
        text = text.replace(needle, "")
    return text


def _lines(capsys: pytest.CaptureFixture[str]) -> list[str]:
    return capsys.readouterr().out.splitlines()


def _failing(failed: tuple[str, ...], what: str) -> list[str]:
    return [
        f"FAIL: the {renderer} renderer lacks {what}" if renderer in failed else held
        for renderer, held in zip(RENDERERS, HELD, strict=True)
    ]


@pytest.mark.feature("seat-note-age")
def test_the_shipped_build_holds_every_renderer(capsys: pytest.CaptureFixture[str]) -> None:
    assert check.main() == 0
    assert _lines(capsys) == HELD


@pytest.mark.feature("seat-note-age")
def test_a_name_with_no_expected_line_stops_the_check(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(check, "NAMES", (*check.NAMES, "a third part"))

    with pytest.raises(ValueError, match="shorter"):
        check.main()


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
    assert _lines(capsys) == _failing(("seat_notes",), what)


@pytest.mark.feature("seat-note-age")
@pytest.mark.parametrize("dropped,what", DROPS, ids=IDS)
def test_a_priming_renderer_that_drops_the_age_or_the_mark_fails_itself_and_the_seat_resource(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], dropped: tuple[str, ...], what: str
) -> None:
    real = prompt.learned_lines

    def learned_lines(learned: list[dict[str, Any]], now: int | None = None) -> list[str]:
        return [_without(line, dropped) for line in real(learned, now)]

    monkeypatch.setattr(prompt, "learned_lines", learned_lines)

    assert check.main() == 1
    assert _lines(capsys) == _failing(("learned_lines", "seat_text"), what)


@pytest.mark.feature("seat-note-age")
def test_a_seat_resource_that_prints_bare_lines_fails_by_name(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from hooks.mcp import culture

    def seat_text(store: Any, slug: str, seat: str) -> str:
        return "\n".join(f"- {note['maturity']}: {note['text']}" for note in store.memory.learned(seat))

    monkeypatch.setattr(culture, "seat_text", seat_text)

    assert check.main() == 1
    assert _lines(capsys) == _failing(("seat_text",), f"{FRESH} and {STALE}")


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
    assert _lines(capsys) == _failing(RENDERERS, what)


@pytest.mark.feature("seat-note-age")
def test_a_label_that_marks_a_fresh_note_fails_every_renderer(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    real = note_age.label

    def label(note: dict[str, Any], now: int) -> str:
        return real(note, now).removesuffix(note_age.STALE) + note_age.STALE

    monkeypatch.setattr(note_age, "label", label)

    assert check.main() == 1
    assert _lines(capsys) == _failing(RENDERERS, FRESH)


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
    assert _lines(capsys) == (_failing(RENDERERS, STALE) if dropped else HELD)
