"""The fresh session check of the ledger comparison answers no once a difference could pass the gate."""

import shutil
from pathlib import Path

import pytest

from scripts.feature_checks import ledger_release
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit

CHECK = "ledger-equivalence-holds-the-release"


@pytest.mark.feature("ledger-equivalence-holds-the-release")
def test_the_registered_check_sees_the_comparison_hold_the_release() -> None:
    assert fresh_proof.CHECKS[CHECK] is ledger_release.held
    assert ledger_release.held()


@pytest.mark.feature("ledger-equivalence-holds-the-release")
@pytest.mark.parametrize(
    ("name", "kept", "broken"),
    [
        ("test.yml", "\n  ledger-equivalence:\n", "\n  other:\n"),
        ("test.yml", "uses: ./.github/workflows/release-equivalence.yml", "uses: ./.github/workflows/semgrep.yml"),
        ("test.yml", " && needs.ledger-equivalence.result == 'success'", ""),
        ("test.yml", "sonar-after-unit, ledger-equivalence,", "sonar-after-unit,"),
        ("release-equivalence.yml", 'equivalence.sh" page', 'equivalence.sh" store'),
        ("release-equivalence.yml", 'run: bash "$GRADER', 'continue-on-error: true\n        run: bash "$GRADER'),
    ],
)
def test_the_registered_check_answers_no_once_a_difference_could_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, kept: str, broken: str
) -> None:
    for source in ("test.yml", "release-equivalence.yml"):
        shutil.copy(ledger_release.WORKFLOWS / source, tmp_path / source)
    text = (tmp_path / name).read_text()
    assert kept in text
    (tmp_path / name).write_text(text.replace(kept, broken))
    monkeypatch.setattr(ledger_release, "WORKFLOWS", tmp_path)
    assert not fresh_proof.CHECKS[CHECK]()
