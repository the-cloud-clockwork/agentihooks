import pytest

from scripts import seat_brief
from scripts.seat_brief import sources

pytestmark = pytest.mark.unit

READS = sources.Reads("agentihooks swarm sw culture show")


def _brief(handoff: str, culture: str, recap: str, canon: int, own: int) -> sources.Brief:
    learned = sources.Learned(
        canon=tuple(f"- canon {number:02d}: " + "c" * 200 for number in range(canon)),
        own=tuple(f"- note {number:04d}: " + "n" * 200 for number in range(own)),
    )
    return sources.Brief("master@sw", handoff, culture, recap, learned, READS)


@pytest.mark.feature("seat-brief-budget")
def test_a_large_handoff_culture_and_canon_print_whole_while_plain_notes_page() -> None:
    handoff = "\n".join(f"handoff line {number:04d} " + "h" * 60 for number in range(270))
    culture = "\n".join(f"culture line {number:04d} " + "k" * 60 for number in range(135))
    brief = _brief(handoff, culture, "", 40, 300)
    assert len(handoff.encode()) > 20000 and len(culture.encode()) > 10000

    out = seat_brief.render(brief)

    assert f"\nHandoff:\n{handoff}\n" in out
    assert f"Culture:\n{culture}\nLatest recap:\n" in out
    assert all(note in out for note in brief.learned.canon)
    assert "clipped" not in out
    assert "\nLearned notes:\nnone\n" in out
    assert out.endswith("\n300 notes omitted; read them with agentihooks seat notes.")
    first = seat_brief.notes_page(brief, seat_brief.DEFAULT_MAX_BYTES, 1)
    assert first.startswith(brief.learned.own[0] + "\n" + brief.learned.own[1] + "\n")


@pytest.mark.feature("seat-brief-budget")
def test_small_whole_parts_leave_the_newest_plain_notes_the_rest_of_the_budget() -> None:
    brief = _brief("A handoff.", "culture", "", 2, 300)

    out = seat_brief.render(brief)

    shown = [note for note in brief.learned.own if note in out]
    assert 0 < len(shown) < 300
    assert shown == list(brief.learned.own[: len(shown)])
    assert len(out.encode()) + 1 <= seat_brief.DEFAULT_MAX_BYTES
    assert out.endswith(f"\n{300 - len(shown)} notes omitted; read them with agentihooks seat notes.")


@pytest.mark.feature("seat-brief-budget")
def test_a_recap_the_present_handoff_does_not_hold_prints_whole() -> None:
    recap = "r" * 9000
    without = seat_brief.render(_brief("", "culture", recap, 0, 0), 1024)
    beside = seat_brief.render(_brief("A handoff.", "culture", recap, 0, 0), 1024)

    assert f"\nLatest recap:\n{recap}\n" in without
    assert f"\nLatest recap:\n{recap}\n" in beside


@pytest.mark.feature("master-interaction-checkpoints")
def test_the_newest_checkpoint_prints_whole_and_older_ones_page() -> None:
    newest, older = "operator\nmaster\n" + "é" * 4000, "operator\nmaster older\n" + "o" * 4000

    text = seat_brief.checkpoint_block([newest, older, older], 3000)

    assert text.startswith(f"Checkpoints:\n{newest}\n")
    assert older not in text
    assert text.endswith("\n2 older checkpoints left out; read them with agentihooks seat checkpoints --limit 3.\n")
    assert seat_brief.checkpoint_block([newest, "small"], 30000) == f"Checkpoints:\n{newest}\n\nsmall\n"
