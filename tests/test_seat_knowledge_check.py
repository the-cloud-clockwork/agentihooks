"""The live check of the golden rules of seat knowledge over the shipped package and over damaged copies of it."""

import runpy
import shutil
from pathlib import Path
from typing import Any

import pytest

from hooks.context import profile_chain
from scripts.feature_checks import seat_knowledge as check
from scripts.handoff import transfers

pytestmark = pytest.mark.unit

PACKAGE = Path(__file__).resolve().parents[1] / "profiles" / "package"
FOUND = (
    "manifestos/DEVELOPMENT-MANIFESTO.md",
    "roles/cicd/.claude/skills/swarm-ci/SKILL.md",
    "roles/engineer/.claude/skills/swarm-engineer/SKILL.md",
    "roles/expert/.claude/rules/expert-role.md",
    "roles/expert/.claude/skills/swarm-expert/SKILL.md",
    "roles/planner/.claude/skills/swarm-planner/SKILL.md",
    "roles/reviewer/.claude/skills/swarm-reviewer/SKILL.md",
)
NAMED = 8
HELD = [
    "the master role holds the golden rules word for word under the operator's order",
    "the seated successor opening calls inherited decisions claims to verify",
    "the unseated successor opening calls inherited decisions claims to verify",
    "the handoff skill calls an inherited decision a claim to verify",
    "the take master skill calls an inherited decision a claim to verify",
    "the master loop skill calls an inherited decision a claim to verify",
    "the master rule calls an inherited decision a claim to verify",
    "the expert handoff skill calls an inherited decision a claim to verify",
    *(f"{path} names the confirmation command and calls an inherited decision a claim to verify" for path in FOUND),
    *(
        f"the {part} keeps what the previous master told the operator as the new master's own word"
        for part in ("master successor opening", *check.OWN_PARTS)
    ),
]
ADDED = "roles/master/.claude/skills/another/SKILL.md"
NAMING = "Confirm it with `agentihooks swarm <slug> confirm-handoff <transfer>`.\n"
GOLDEN_LOST = "FAIL: the master role lost or changed the golden rules: roles/master/.claude/rules/golden-rules.md"
OPENINGS_LOST = [
    "FAIL: the seated successor opening no longer calls inherited decisions claims to verify",
    "FAIL: the unseated successor opening no longer calls inherited decisions claims to verify",
]
TEXTS = [(path, part, line) for line, (part, path) in enumerate(check.TEXTS, 3)]
TITLE = "# Golden Rules"
ORDER = "these are golden rules and we must not forget them."
FIRST_SECTION = "## What OpenRig does"
SLIPPED = "\n- A rule nobody ordered, slipped in above the pinned sections.\n"


@pytest.fixture
def copy(tmp_path: Path) -> Path:
    return Path(shutil.copytree(PACKAGE, tmp_path / "package", ignore=shutil.ignore_patterns("__pycache__")))


def _lines(capsys: pytest.CaptureFixture[str]) -> list[str]:
    return capsys.readouterr().out.splitlines()


@pytest.mark.feature("master-golden-rules")
def test_the_shipped_package_holds_every_part_and_each_is_listed(capsys: pytest.CaptureFixture[str]) -> None:
    assert profile_chain.PACKAGE_ROLES.resolve() == PACKAGE / "roles"
    assert check.main() == 0
    assert _lines(capsys) == HELD


@pytest.mark.feature("master-golden-rules")
def test_a_copy_of_the_shipped_package_passes(copy: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert check.main(copy) == 0
    assert _lines(capsys) == HELD


@pytest.mark.feature("master-golden-rules")
@pytest.mark.parametrize(
    "damage",
    [
        lambda text: "",
        lambda text: text.replace("Knowledge has trust levels", "Knowledge has levels of trust"),
        lambda text: text + "- One more rule nobody ordered.\n",
        lambda text: text.replace(ORDER, "these are rules."),
        lambda text: text.replace(FIRST_SECTION, "## What it does"),
        lambda text: text[text.index(FIRST_SECTION) :] + text[: text.index(FIRST_SECTION)],
        lambda text: text.replace(TITLE, "# Seat Rules", 1),
        lambda text: text.replace(FIRST_SECTION, FIRST_SECTION + SLIPPED + FIRST_SECTION),
        lambda text: text.replace("creayed", "created"),
    ],
    ids=[
        "emptied",
        "reworded",
        "extended",
        "warrant gone",
        "heading renamed",
        "order after the sections",
        "title renamed",
        "first heading twice",
        "order reworded",
    ],
)
def test_a_changed_golden_rules_file_fails_by_name(copy: Path, capsys: pytest.CaptureFixture[str], damage: Any) -> None:
    file = copy / check.GOLDEN
    file.write_text(damage(file.read_text()))

    assert check.main(copy) == 1
    assert _lines(capsys) == [GOLDEN_LOST, *HELD[1:]]


@pytest.mark.feature("master-golden-rules")
def test_a_missing_golden_rules_file_fails_by_name(copy: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (copy / check.GOLDEN).unlink()

    assert check.main(copy) == 1
    assert _lines(capsys) == [GOLDEN_LOST, *HELD[1:]]


@pytest.mark.feature("handoff-decisions-are-claims")
@pytest.mark.parametrize("path,part,line", TEXTS, ids=[part for _, part, _ in TEXTS])
def test_a_text_that_drops_the_claim_fails_by_name(
    copy: Path, capsys: pytest.CaptureFixture[str], path: str, part: str, line: int
) -> None:
    expected = [*HELD]
    expected[line] = f"FAIL: the {part} no longer calls an inherited decision a claim to verify: {path}"
    file = copy / path
    file.write_text(" ".join(file.read_text().split()).replace("never an order", "always an order"))
    assert check.main(copy) == 1
    assert _lines(capsys) == expected
    file.unlink()
    assert check.main(copy) == 1
    if part in check.OWN_PARTS:
        expected[HELD.index(check.OWN_HELD.format(part=part))] = check.OWN_LOST.format(part=part)
    assert _lines(capsys) == expected


@pytest.mark.feature("handoff-decisions-are-claims")
@pytest.mark.parametrize("part", check.OWN_PARTS)
def test_a_master_text_that_drops_the_previous_masters_word_fails_by_name(
    copy: Path, capsys: pytest.CaptureFixture[str], part: str
) -> None:
    file = copy / dict(check.TEXTS)[part]
    file.write_text(" ".join(file.read_text().split()).replace("is your own word", "is a claim"))

    assert check.main(copy) == 1
    lost = {check.OWN_HELD.format(part=part): check.OWN_LOST.format(part=part)}
    assert _lines(capsys) == [lost.get(line, line) for line in HELD]


@pytest.mark.feature("handoff-decisions-are-claims")
def test_a_master_opening_that_drops_the_previous_masters_word_fails(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(transfers, "OWN_WORD", "")

    assert check.main() == 1
    part = "master successor opening"
    lost = {check.OWN_HELD.format(part=part): check.OWN_LOST.format(part=part)}
    assert _lines(capsys) == [lost.get(line, line) for line in HELD]


@pytest.mark.feature("handoff-decisions-are-claims")
def test_a_claim_wrapped_across_lines_still_counts(copy: Path, capsys: pytest.CaptureFixture[str]) -> None:
    file = copy / TEXTS[0][0]
    file.write_text(check.CLAIM.replace(" ", "\n   ") + "\n")

    assert check.main(copy) == 0
    assert _lines(capsys) == HELD


@pytest.mark.feature("handoff-decisions-are-claims")
@pytest.mark.parametrize("seated,line", [(True, 1), (False, 2)], ids=["seated", "unseated"])
def test_an_opening_that_drops_the_claims_sentence_fails_by_kind(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], seated: bool, line: int
) -> None:
    kind = "seated" if seated else "unseated"
    expected = [*HELD]
    expected[line] = f"FAIL: the {kind} successor opening no longer calls inherited decisions claims to verify"
    real, damaged = transfers.priming, seated

    def priming(slug: str, transfer: dict[str, Any] | None, *, seated: bool = True) -> str:
        text = real(slug, transfer, seated=seated)
        return text.replace(transfers.CLAIMS, "") if seated is damaged else text

    monkeypatch.setattr(transfers, "priming", priming)

    assert check.main() == 1
    assert _lines(capsys) == expected


@pytest.mark.feature("handoff-decisions-are-claims")
@pytest.mark.parametrize(
    "damage",
    [
        lambda real, slug, transfer, seated: real(slug, transfer, seated=seated).replace("confirm-handoff", "confirm"),
        lambda real, slug, transfer, seated: real(slug, transfer, seated=not seated),
    ],
    ids=["confirmation command changed", "seated flag swapped"],
)
def test_an_opening_with_another_command_or_the_handoff_on_the_wrong_kind_fails_both_kinds(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], damage: Any
) -> None:
    real = transfers.priming

    def priming(slug: str, transfer: dict[str, Any] | None, *, seated: bool = True) -> str:
        return damage(real, slug, transfer, seated)

    monkeypatch.setattr(transfers, "priming", priming)

    assert check.main() == 1
    assert _lines(capsys) == [HELD[0], *OPENINGS_LOST, *HELD[3:]]


@pytest.mark.feature("handoff-decisions-are-claims")
def test_a_weakened_claims_constant_fails_both_openings(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(transfers, "CLAIMS", transfers.CLAIMS.replace("never an order", "sometimes an order"))

    assert check.main() == 1
    assert _lines(capsys) == [HELD[0], *OPENINGS_LOST, *HELD[3:]]


@pytest.mark.feature("handoff-decisions-are-claims")
def test_a_missing_file_reads_as_empty_text(copy: Path) -> None:
    assert check.read(copy / "skills" / "gone" / "SKILL.md") == ""


@pytest.mark.feature("handoff-decisions-are-claims")
@pytest.mark.parametrize(
    "claim,status,line",
    [
        (check.CLAIM, 0, f"{ADDED} names the confirmation command and calls an inherited decision a claim to verify"),
        (
            "",
            1,
            f"FAIL: {ADDED} names the confirmation command and does not call an inherited decision a claim to verify",
        ),
    ],
    ids=["with the claim", "without the claim"],
)
def test_another_text_that_names_the_confirmation_command_is_found_and_held_to_the_claim(
    copy: Path, capsys: pytest.CaptureFixture[str], claim: str, status: int, line: str
) -> None:
    file = copy / ADDED
    file.parent.mkdir(parents=True)
    file.write_text(NAMING + claim + "\n")

    expected = [*HELD]
    expected.insert(NAMED + sorted([*FOUND, ADDED]).index(ADDED), line)
    assert check.main(copy) == status
    assert _lines(capsys) == expected


@pytest.mark.feature("handoff-decisions-are-claims")
@pytest.mark.parametrize("path", FOUND, ids=[Path(path).parent.name for path in FOUND])
def test_a_role_text_that_names_the_command_and_drops_the_claim_fails_by_path(
    copy: Path, capsys: pytest.CaptureFixture[str], path: str
) -> None:
    lost = [*HELD]
    lost[NAMED + FOUND.index(path)] = (
        f"FAIL: {path} names the confirmation command and does not call an inherited decision a claim to verify"
    )
    file = copy / path
    file.write_text(" ".join(file.read_text().split()).replace("never an order", "always an order"))
    assert check.main(copy) == 1
    assert _lines(capsys) == lost
    file.unlink()
    assert check.main(copy) == 0
    assert _lines(capsys) == [line for index, line in enumerate(HELD) if index != NAMED + FOUND.index(path)]


@pytest.mark.feature("handoff-decisions-are-claims")
@pytest.mark.parametrize("path", FOUND, ids=[Path(path).parent.name for path in FOUND])
def test_a_shipped_role_text_names_the_command_and_carries_the_claim(path: str) -> None:
    assert check.CONFIRMATION in check.read(PACKAGE / path)
    assert check.claimed(PACKAGE, path)


@pytest.mark.feature("master-golden-rules")
@pytest.mark.parametrize("damaged,status", [(False, 0), (True, 1)], ids=["shipped", "damaged"])
def test_run_as_a_program_the_check_exits_with_its_status(
    copy: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], damaged: bool, status: int
) -> None:
    if damaged:
        (copy / check.GOLDEN).unlink()
    monkeypatch.setattr(profile_chain, "PACKAGE_ROLES", copy / "roles")

    with pytest.raises(SystemExit) as stopped:
        runpy.run_path(str(check.__file__), run_name="__main__")

    assert stopped.value.code == status
    assert _lines(capsys) == ([GOLDEN_LOST, *HELD[1:]] if damaged else HELD)
