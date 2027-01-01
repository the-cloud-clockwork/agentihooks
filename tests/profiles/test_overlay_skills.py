"""A chain that declares disclosure lists the skills its overlays ship beside the skills its profiles name."""

import json
from pathlib import Path
from typing import Any

import pytest

from tests.profiles.doctrine_world import disclose
from tests.profiles.doctrine_world import doctrine_world as doctrine_world
from tests.skill_copies import copied
from tests.test_profile_render import _commit, _write
from tests.test_profile_render import world as world

OVERLAY = "tuner"
FRONT = ["eng-skill", "swarm-engineer", "tune"]
PERSONAS = {"claude": "CLAUDE.md", "codex": "AGENTS.md"}


@pytest.fixture
def tuned(doctrine_world: dict[str, Path]) -> dict[str, Path]:
    """The fixture bundle with an overlay for engineers that ships one skill."""
    overlay = doctrine_world["profiles"] / OVERLAY
    _write(overlay / "profile.yml", f"name: {OVERLAY}\nkind: overlay\nwears: [engineer]\n")
    _write(overlay / ".claude" / "skills" / "tune" / "SKILL.md", "---\nname: tune\ndescription: Tunes a run\n---\n")
    _write(overlay / ".claude" / "skills" / "tune" / "scripts" / "run.sh", "#!/usr/bin/env bash\ntrue\n")
    _commit(doctrine_world["bundle"], "tuner overlay")
    return doctrine_world


@pytest.mark.feature("profile-disclosure-overlay-skills")
@pytest.mark.parametrize("target", sorted(PERSONAS))
def test_the_skill_of_a_worn_overlay_is_listed_beside_the_named_ones(tuned: dict[str, Path], target: str) -> None:
    from scripts.profiles import render

    disclose(tuned["profiles"])
    home = render.render(target, "engineer", overlays=[OVERLAY])
    assert home is not None

    assert sorted(path.parent.name for path in (home / "skills").glob("*/SKILL.md")) == FRONT
    assert (home / "skills" / "tune" / "scripts" / "run.sh").is_file()
    assert sorted(json.loads((home / render.binding.FILE).read_text())["skills"]) == FRONT
    persona = (home / PERSONAS[target]).read_text()
    assert "Available skills: /swarm-engineer, /eng-skill, /tune" in persona
    assert "- skill/tune" not in persona and "- skill/pkg-skill" in persona
    assert len(persona) < 20_000
    assert render.render(target, "engineer", overlays=[OVERLAY]) is None


@pytest.mark.feature("profile-disclosure-overlay-skills")
def test_an_install_into_the_harness_home_lists_the_skill_of_an_allowed_overlay(
    tuned: dict[str, Path], world: dict[str, Any], tmp_path: Path
) -> None:
    from scripts.profiles import render

    disclose(tuned["profiles"])
    base = tuned["profiles"] / "dc-base" / "profile.yml"
    base.write_text(f"{base.read_text()}allowedOverlays: [{OVERLAY}]\n")
    chain = world["install"]._resolve_profile_chain(f"engineer,{OVERLAY}")
    compiled = render.native_plan(chain, tmp_path / "home")

    assert compiled is not None
    assert compiled.placed["skill/tune"] == "front"
    assert compiled.placed["skill/pkg-skill"] == "demand"


@pytest.mark.feature("profile-disclosure-overlay-skills")
def test_a_named_skill_nobody_ships_is_refused_with_an_overlay_worn(tuned: dict[str, Path]) -> None:
    from scripts.profiles import doctrine, render

    disclose(tuned["profiles"])
    manifest = tuned["profiles"] / "engineer" / "profile.yml"
    manifest.write_text(manifest.read_text().replace("eng-skill]", "eng-skill, tunes]"))
    _commit(tuned["bundle"], "names a skill nobody ships")
    with pytest.raises(doctrine.DoctrineError, match="unknown front door skill tunes; nearest: tune"):
        render.render_claude("engineer", overlays=[OVERLAY])


@pytest.mark.feature("profile-disclosure-overlay-skills")
def test_an_overlay_with_a_skill_leaves_an_inline_chain_inline(tuned: dict[str, Path]) -> None:
    from scripts.profiles import doctrine, render

    home = render.render_claude("engineer", overlays=[OVERLAY])
    assert home is not None
    assert not (home / doctrine.DIR).exists()
    assert copied(home / "skills" / "tune")
    assert "Available skills" not in (home / "CLAUDE.md").read_text()
