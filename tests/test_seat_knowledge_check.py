"""The live check of the golden rules of seat knowledge over the shipped package and over damaged copies of it."""

import shutil
from pathlib import Path
from typing import Any

import pytest

from hooks.context import profile_chain
from scripts.feature_checks import seat_knowledge as check
from scripts.handoff import transfers

pytestmark = pytest.mark.unit

PACKAGE = Path(__file__).resolve().parents[1] / "profiles" / "package"
HELD = [
    "the master role holds the golden rules word for word under the operator's order",
    "the seated successor opening calls inherited decisions claims to verify",
    "the unseated successor opening calls inherited decisions claims to verify",
    "the handoff skill calls an inherited decision a claim to verify",
    "the take master skill calls an inherited decision a claim to verify",
    "the master loop skill calls an inherited decision a claim to verify",
    "the master rule calls an inherited decision a claim to verify",
]
GOLDEN_LOST = "FAIL: the master role lost or changed the golden rules: roles/master/.claude/rules/golden-rules.md"
TEXTS = [
    ("skills/handoff/SKILL.md", "handoff skill", 3),
    ("skills/take-master/SKILL.md", "take master skill", 4),
    ("roles/master/.claude/skills/swarm-master/SKILL.md", "master loop skill", 5),
    ("roles/master/.claude/rules/master-role.md", "master rule", 6),
]


@pytest.fixture
def copy(tmp_path: Path) -> Path:
    shutil.copytree(PACKAGE / "roles" / "master", tmp_path / "roles" / "master")
    for skill in ("handoff", "take-master"):
        shutil.copytree(PACKAGE / "skills" / skill, tmp_path / "skills" / skill)
    return tmp_path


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
        lambda text: text.replace(check.WARRANT, "these are rules."),
        lambda text: text.replace(check.FIRST_SECTION, "## What it does"),
        lambda text: text[text.index(check.FIRST_SECTION) :] + text[: text.index(check.FIRST_SECTION)],
    ],
    ids=["emptied", "reworded", "extended", "warrant gone", "heading renamed", "order after the sections"],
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
    assert _lines(capsys) == expected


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
    real, dropped = transfers.priming, seated

    def priming(slug: str, transfer: dict[str, Any] | None, *, seated: bool = True) -> str:
        text = real(slug, transfer, seated=seated)
        return text.replace(transfers.CLAIMS, "") if seated is dropped else text

    monkeypatch.setattr(transfers, "priming", priming)

    assert check.main() == 1
    assert _lines(capsys) == expected
