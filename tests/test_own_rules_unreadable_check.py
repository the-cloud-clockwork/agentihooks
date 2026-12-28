from pathlib import Path

import pytest

from scripts.feature_checks import own_rules_unreadable
from scripts.swarm import fresh_proof

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.feature("type-proof-names-static-findings")
def test_the_unreadable_scan_fresh_check_is_registered_and_passes() -> None:
    assert fresh_proof.CHECKS["own-rules-unreadable"] is own_rules_unreadable.check
    assert fresh_proof.CHECKS["own-rules-unreadable"]()


@pytest.mark.feature("type-proof-names-static-findings")
@pytest.mark.parametrize(
    "old,new",
    [
        ('echo "held=true" >> "$GITHUB_OUTPUT"', "true"),
        ("::error title=own-rules::", "::warning title=own-rules::"),
        ("run: exit 1", "run: exit 0"),
    ],
    ids=["held", "title", "exit"],
)
def test_the_unreadable_scan_fresh_check_rejects_lost_protection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, old: str, new: str
) -> None:
    target = tmp_path / ".github/workflows/proofs.yml"
    target.parent.mkdir(parents=True)
    target.write_text((ROOT / ".github/workflows/proofs.yml").read_text().replace(old, new))
    monkeypatch.setattr(fresh_proof, "SOURCE", tmp_path)
    assert not fresh_proof.CHECKS["own-rules-unreadable"]()
