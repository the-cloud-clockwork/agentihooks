"""The fresh session check that the plain profile lists the skills its overlays ship."""

from pathlib import Path

import pytest

from scripts.feature_checks import plain_profile
from scripts.swarm import fresh_proof
from tests.test_bundle_rules_guard import loaded_bundle
from tests.test_plain_profile_check import with_plain_profile

OVERLAY = "notes"
SKILL = "---\nname: take-notes\ndescription: Takes a note\n---\n"


def with_worn_overlay(root: Path) -> Path:
    """Let the plain profile of the bundle wear an overlay that ships one skill, and give that skill's file."""
    manifest = root / "profiles" / plain_profile.PROFILE / "profile.yml"
    manifest.write_text(f"{manifest.read_text()}allowedOverlays: [{OVERLAY}]\n")
    skill = root / "profiles" / OVERLAY / ".claude" / "skills" / "take-notes" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text(SKILL)
    (root / "profiles" / OVERLAY / "profile.yml").write_text(f"name: {OVERLAY}\n")
    return skill


@pytest.mark.feature("overlay-skills-listed")
def test_the_check_passes_only_while_the_skill_of_a_worn_overlay_is_listed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.profiles import doctrine, render

    loaded_bundle(tmp_path / "bundle")
    with_plain_profile(tmp_path / "bundle")
    with_worn_overlay(tmp_path / "bundle")
    assert fresh_proof.CHECKS["overlay-skills-listed"]() is True
    monkeypatch.setattr(render, "_disclosed", doctrine.declared)
    assert fresh_proof.CHECKS["overlay-skills-listed"]() is False


@pytest.mark.feature("overlay-skills-listed")
@pytest.mark.parametrize("missing", ["overlay skill", "on demand layout"])
def test_the_check_fails_with_nothing_to_list(tmp_path: Path, missing: str) -> None:
    loaded_bundle(tmp_path / "bundle")
    with_plain_profile(tmp_path / "bundle", None if missing == "on demand layout" else plain_profile.FLOORS)
    skill = with_worn_overlay(tmp_path / "bundle")
    if missing == "overlay skill":
        skill.unlink()
    assert fresh_proof.CHECKS["overlay-skills-listed"]() is False
