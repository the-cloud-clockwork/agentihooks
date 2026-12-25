"""A disclosed chain leaves the skills of enabled plugins out of its index: each harness lists them itself."""

from pathlib import Path

import pytest

from tests.profiles.doctrine_world import disclose
from tests.profiles.doctrine_world import doctrine_world as doctrine_world
from tests.test_profile_render import _commit, _write
from tests.test_profile_render import world as world

PLUGIN = "---\nname: to-spec\ndescription: A skill an enabled plugin ships\n---\n\nPLUGIN SKILL MARKER\n"


@pytest.fixture
def plugin(doctrine_world: dict[str, Path], monkeypatch: pytest.MonkeyPatch) -> Path:
    from scripts.profiles import render

    folder = doctrine_world["bundle"] / "plugin" / "to-spec"
    _write(folder / "SKILL.md", PLUGIN)
    _write(folder / "scripts" / "spec.sh", "#!/usr/bin/env bash\ntrue\n")
    _commit(doctrine_world["bundle"], "an installed plugin skill")
    monkeypatch.setattr(render.plugins, "plugin_skills", lambda *_: {"to-spec": folder})
    return folder


@pytest.mark.feature("profile-disclosure-plugin-skills")
def test_the_shared_index_names_no_plugin_skill_and_keeps_no_copy_of_one(
    doctrine_world: dict[str, Path], plugin: Path
) -> None:
    from scripts.profiles import doctrine, render

    disclose(doctrine_world["profiles"])
    home = render.render_claude("engineer")
    assert home is not None
    persona = (home / "CLAUDE.md").read_text()
    assert "skill/to-spec" not in persona and "skill/pkg-skill" in persona
    assert "skill/to-spec" not in doctrine.index(home) and "skill/pkg-skill" in doctrine.index(home)
    assert not (home / "doctrine" / "skills" / "to-spec").exists()
    assert not (home / "skills" / "to-spec").exists()
    assert (home / "doctrine" / "skills" / "pkg-skill" / "SKILL.md").is_file()
    with pytest.raises(doctrine.DoctrineError):
        doctrine.read(home, "skill/to-spec")


@pytest.mark.feature("profile-disclosure-plugin-skills")
@pytest.mark.parametrize("target", ["codex", "copilot"])
def test_a_disclosed_codex_or_copilot_home_lists_every_plugin_skill_itself(
    doctrine_world: dict[str, Path], plugin: Path, target: str
) -> None:
    from scripts.profiles import render

    disclose(doctrine_world["profiles"])
    home = (render.render_codex if target == "codex" else render.render_copilot)("engineer")
    assert home is not None
    listed = sorted(path.parent.name for path in (home / "skills").glob("*/SKILL.md"))
    assert listed == ["eng-skill", "swarm-engineer", "to-spec"]
    assert (home / "skills" / "to-spec" / "SKILL.md").read_text() == PLUGIN
    assert (home / "skills" / "to-spec" / "scripts" / "spec.sh").is_file()
    assert (home / "skills" / "pkg-skill" / "scripts" / "run.sh").is_file()
    assert not (home / "skills" / "pkg-skill" / "SKILL.md").exists()
    assert "skill/to-spec" not in (home / ("AGENTS.md" if target == "codex" else "copilot-instructions.md")).read_text()


@pytest.mark.feature("profile-disclosure-plugin-skills")
def test_a_plugin_skill_the_front_door_names_stays_in_the_catalogue(
    doctrine_world: dict[str, Path], plugin: Path
) -> None:
    from scripts.profiles import doctrine, render

    manifest = doctrine_world["profiles"] / "engineer" / "profile.yml"
    manifest.write_text(manifest.read_text() + "disclosure:\n  skills: [swarm-engineer, eng-skill, to-spec]\n")
    _commit(doctrine_world["bundle"], "a plugin skill on the front door")
    home = render.render_claude("engineer")
    assert home is not None
    assert not (home / "skills" / "to-spec").is_symlink() and (home / "skills" / "to-spec" / "SKILL.md").is_file()
    assert doctrine.read(home, "skill/to-spec") == PLUGIN


@pytest.mark.feature("profile-disclosure-plugin-skills")
def test_a_disclosed_copilot_home_follows_a_plugin_skill_to_its_new_install(
    doctrine_world: dict[str, Path], plugin: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from scripts.profiles import render

    disclose(doctrine_world["profiles"])
    assert render.render_copilot("engineer") is not None
    upgraded = tmp_path / "plugin-2" / "to-spec"
    _write(upgraded / "SKILL.md", PLUGIN.replace("MARKER", "MARKER 2"))
    monkeypatch.setattr(render.plugins, "plugin_skills", lambda *_: {"to-spec": upgraded})
    home = render.render_copilot("engineer")
    assert home is not None
    assert (home / "skills" / "to-spec" / "SKILL.md").read_text() == PLUGIN.replace("MARKER", "MARKER 2")
