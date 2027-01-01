"""Front door skills are real folders: whole, checked by digest, written again when damaged."""

import shutil
from pathlib import Path
from typing import Any

import pytest

from tests.profiles.doctrine_world import disclose
from tests.profiles.doctrine_world import doctrine_world as doctrine_world
from tests.profiles.test_native_install import _install, _skills
from tests.profiles.test_native_install import machine as machine
from tests.skill_copies import copied
from tests.test_profile_render import _write
from tests.test_profile_render import world as world


@pytest.fixture
def source(doctrine_world: dict[str, Path]) -> Path:
    """The source of a front door skill with a script and a link inside its folder."""
    skill = doctrine_world["profiles"] / "engineer" / ".claude" / "skills" / "eng-skill"
    _write(skill / "scripts" / "run.sh", "#!/usr/bin/env bash\necho RUN\n").chmod(0o755)
    (skill / "run").symlink_to("scripts/run.sh")
    disclose(doctrine_world["profiles"])
    return skill


def _damage(folder: Path, kind: str) -> None:
    script = folder / "scripts" / "run.sh"
    if kind == "changed":
        script.write_text("#!/usr/bin/env bash\necho OTHER\n")
    elif kind == "missing":
        script.unlink()
    elif kind == "mode":
        script.chmod(0o644)
    elif kind == "extra":
        _write(folder / "extra.md", "EXTRA\n")
    else:
        shutil.rmtree(folder)


def _whole(folder: Path) -> bool:
    script = folder / "scripts" / "run.sh"
    return (
        folder.is_dir()
        and not folder.is_symlink()
        and script.read_text().endswith("echo RUN\n")
        and script.stat().st_mode & 0o111 == 0o111
        and (folder / "run").resolve() == script.resolve()
        and not (folder / "extra.md").exists()
    )


@pytest.mark.parametrize("kind", ["changed", "missing", "mode", "extra", "gone"])
@pytest.mark.feature("profile-skill-folders")
def test_a_damaged_front_door_skill_renders_the_home_anew(source: Path, kind: str) -> None:
    from scripts.profiles import render

    home = render.render_claude("engineer")
    assert home is not None and _whole(home / "skills" / "eng-skill")
    assert render.render_claude("engineer") is None

    _damage(home / "skills" / "eng-skill", kind)
    again = render.render_claude("engineer")

    assert again is not None and _whole(again / "skills" / "eng-skill")
    assert source.is_dir() and _whole(source)


@pytest.mark.feature("profile-skill-folders")
def test_the_cache_a_script_leaves_in_its_folder_is_no_damage(source: Path) -> None:
    from scripts.profiles import render

    home = render.render_claude("engineer")
    assert home is not None
    _write(home / "skills" / "eng-skill" / "scripts" / "__pycache__" / "run.pyc", "cache")
    assert render.render_claude("engineer") is None


@pytest.mark.parametrize("target", ["codex", "copilot"])
@pytest.mark.feature("profile-skill-folders")
def test_a_codex_or_copilot_home_reads_the_checked_folder(source: Path, target: str) -> None:
    from scripts.profiles import render

    home = (render.render_codex if target == "codex" else render.render_copilot)("engineer")
    assert home is not None
    folder = home / "skills" / "eng-skill"
    assert folder.is_symlink() is (target == "copilot")
    assert _whole(folder.resolve())


@pytest.mark.parametrize("target", ["claude", "codex"])
@pytest.mark.feature("skill-sync-cache")
def test_no_link_is_left_for_the_files_of_a_skill_in_a_rendered_home(
    source: Path, doctrine_world: dict[str, Path], target: str
) -> None:
    from scripts.profiles import render

    _write(doctrine_world["package"] / "skills" / "pkg-skill" / "notes.md", "NOTES\n")
    home = (render.render_codex if target == "codex" else render.render_claude)("engineer")
    assert home is not None
    links = [path.relative_to(home / "skills") for path in (home / "skills").rglob("*") if path.is_symlink()]
    assert links == [Path("eng-skill", "run")]
    assert (home / "skills" / "pkg-skill" / "notes.md").read_text() == "NOTES\n"
    assert not (home / "skills" / "pkg-skill" / "SKILL.md").exists()


@pytest.mark.parametrize("target", ["claude", "codex", "copilot"])
@pytest.mark.parametrize("kind", ["changed", "missing", "mode", "extra", "gone"])
@pytest.mark.feature("profile-skill-folders")
def test_the_next_install_writes_a_damaged_folder_again_and_the_check_reports_it(
    machine: Any, source: Path, target: str, kind: str
) -> None:
    from scripts import deps_preflight

    _install(machine, target)
    folder = _skills(target) / "eng-skill"
    assert _whole(folder)

    _damage(folder, kind)
    assert [dep.id for dep in deps_preflight.unsatisfied() if dep.kind == "skill"] == ["skill:eng-skill"]
    _install(machine, target)
    assert not [dep for dep in deps_preflight.unsatisfied() if dep.kind == "skill"]

    assert _whole(folder)
    kept = list((Path.home() / ".agentihooks" / "set-aside").glob("*-eng-skill"))
    assert len(kept) == (0 if kind == "gone" else 1)


@pytest.mark.feature("profile-skill-folders")
def test_a_changed_folder_whose_source_is_gone_is_set_aside(
    machine: Any, source: Path, doctrine_world: dict[str, Path]
) -> None:
    _install(machine, "claude")
    folder = _skills("claude") / "eng-skill"
    _damage(folder, "extra")
    manifest = doctrine_world["profiles"] / "engineer" / "profile.yml"
    manifest.write_text(manifest.read_text().replace(", eng-skill]", "]"))
    shutil.rmtree(source)
    _install(machine, "claude")
    assert not folder.exists()
    kept = list((Path.home() / ".agentihooks" / "set-aside").glob("*-eng-skill"))
    assert [(path / "extra.md").is_file() for path in kept] == [True]


@pytest.mark.feature("profile-skill-folders")
def test_a_new_source_replaces_the_folder_and_an_unshipped_skill_leaves(
    machine: Any, source: Path, doctrine_world: dict[str, Path]
) -> None:
    _install(machine, "claude")
    folder = _skills("claude") / "eng-skill"
    (source / "SKILL.md").write_text("---\nname: eng-skill\n---\nNEW TEXT\n")
    _install(machine, "claude")
    assert "NEW TEXT" in (folder / "SKILL.md").read_text()
    assert not (Path.home() / ".agentihooks" / "set-aside").exists()

    manifest = doctrine_world["profiles"] / "engineer" / "profile.yml"
    manifest.write_text(manifest.read_text().replace(", eng-skill]", "]"))
    shutil.rmtree(source)
    _install(machine, "claude")
    assert not folder.exists()


@pytest.mark.feature("skill-sync-cache")
@pytest.mark.parametrize("damage", ["changed", "gone"])
@pytest.mark.parametrize("target", ["claude", "codex"])
def test_a_damaged_skill_copy_renders_an_inline_home_anew(world: dict[str, Any], target: str, damage: str) -> None:
    from scripts.profiles import render

    def drawn() -> Path | None:
        home = render.render_claude("rb-role") if target == "claude" else render.render_codex("rb-role")
        return home and home / "skills" / "role-skill"

    skill = drawn()
    assert skill is not None and drawn() is None
    if damage == "gone":
        shutil.rmtree(skill)
    else:
        (skill / "SKILL.md").write_text("DAMAGED\n")

    again = drawn()
    assert again is not None and copied(again, world["bundle"] / "profiles/rb-kit/.claude/skills/role-skill")
    assert drawn() is None


@pytest.mark.feature("skill-sync-cache")
def test_what_codex_or_the_operator_adds_to_a_rendered_skills_folder_is_no_damage(world: dict[str, Any]) -> None:
    from scripts.profiles import render

    out = render.render_codex("rb-role")
    assert out is not None
    _write(out / "skills" / ".system" / "own" / "SKILL.md", "codex's own\n")
    _write(out.parent / "claude" / "skills" / "mine" / "SKILL.md", "---\nname: mine\n---\n")
    assert render.render_codex("rb-role") is None


@pytest.mark.feature("skill-sync-cache")
def test_new_text_in_a_codex_skill_of_the_bundle_renders_the_codex_home_anew(world: dict[str, Any]) -> None:
    from scripts.profiles import render

    source = _write(world["bundle"] / ".codex/skills/own/SKILL.md", "---\nname: own\n---\n")
    assert render.render_codex("rb-role") is not None and render.render_codex("rb-role") is None
    source.write_text("---\nname: own\n---\nNEW TEXT\n")
    again = render.render_codex("rb-role")
    assert again is not None and copied(again / "skills" / "own", source.parent)


@pytest.mark.feature("profile-skill-folders")
def test_a_real_folder_nobody_recorded_stays(machine: Any, source: Path) -> None:
    folder = _skills("claude") / "eng-skill"
    _write(folder / "SKILL.md", "MINE\n")
    _install(machine, "claude")
    assert [path.name for path in folder.iterdir()] == ["SKILL.md"]
    assert (folder / "SKILL.md").read_text() == "MINE\n"
