import pytest

from scripts import seat_brief
from scripts.seat_brief import sources

pytestmark = pytest.mark.unit

READS = sources.Reads("agentihooks swarm sw culture show")


@pytest.mark.feature("seat-brief-budget")
def test_fitting_continuity_keeps_the_complete_brief_unchanged() -> None:
    brief = sources.Brief("eng-1@sw", "Complete handoff.", "Shared culture.", "Latest recap.", sources.Learned(), READS)

    assert seat_brief.render(brief, 512) == (
        "Seat eng-1@sw.\n"
        "Culture:\nShared culture.\n"
        "Handoff:\nComplete handoff.\n"
        "Latest recap:\nLatest recap.\n"
        "Canon notes:\nnone\n"
        "Learned notes:\nnone\n"
        "Checkpoints:\nnone\n"
        "0 notes omitted; read them with agentihooks seat notes."
    )


@pytest.mark.parametrize("character", ["x", "漢"], ids=["ascii", "utf8"])
@pytest.mark.parametrize("budget", [1024, 16000])
@pytest.mark.feature("seat-brief-budget")
def test_oversized_culture_preserves_whole_handoff_and_latest_recap(character: str, budget: int) -> None:
    handoff = "Complete handoff: resume the pending change.\nKeep the 漢字 evidence."
    recap = "Complete latest recap: prior checks passed.\nThe next step is review."
    brief = sources.Brief("eng-1@sw", handoff, character * 20000, recap, sources.Learned(), READS)

    out = seat_brief.render(brief, budget) + "\n"

    assert f"\nHandoff:\n{handoff}\nLatest recap:\n{recap}\nCanon notes:\n" in out
    assert out.startswith(f"Seat eng-1@sw.\nCulture:\n{character}")
    assert " bytes dropped; read it whole with agentihooks swarm sw culture show.\nHandoff:\n" in out
    assert len(out.encode("utf-8")) <= budget
    assert "�" not in out
    assert out.endswith("0 notes omitted; read them with agentihooks seat notes.\n")


@pytest.mark.feature("seat-brief-budget")
def test_a_small_budget_holds_handoff_and_recap_to_their_share_with_clip_lines() -> None:
    handoff = "Complete handoff: resume the pending change.\nKeep the 漢字 evidence."
    recap = "Complete latest recap: prior checks passed.\nThe next step is review."
    brief = sources.Brief("eng-1@sw", handoff, "x" * 20000, recap, sources.Learned(), READS)

    out = seat_brief.render(brief, 512) + "\n"

    assert len(out.encode("utf-8")) <= 512
    reads = (
        ("Culture", "x" * 20000, "agentihooks swarm sw culture show"),
        ("Handoff", handoff, "agentihooks seat handoff"),
        ("Latest recap", recap, "agentihooks seat recap"),
    )
    for label, _, command in reads:
        assert f"\n{label} clipped: " in out and f" read it whole with {command}.\n" in out
    room = 512 - len((seat_brief.body("eng-1@sw", [seat_brief.NONE] * 6) + seat_brief.footer(0) + "\n").encode())
    cap = (room - sum(seat_brief.clip_cost(seat_brief.Part(*part)) for part in reads)) * 3 // 12
    kept = [
        out.split(f"\n{label}:\n", 1)[1].split(f"\n{label} clipped: ", 1)[0] for label in ("Handoff", "Latest recap")
    ]
    assert sum(len(text.encode("utf-8")) for text in kept) <= cap + 2 * len(seat_brief.NONE)
    assert out.endswith("0 notes omitted; read them with agentihooks seat notes.\n")
