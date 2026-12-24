"""A front door skill nobody ships leaves a live home complete and reported; a strict render still refuses it."""

import json
import shutil
from pathlib import Path

import pytest

from tests.profiles.doctrine_world import doctrine_world as doctrine_world
from tests.test_profile_render import _commit, _write
from tests.test_profile_render import world as world

PERSONAS = {"claude": "CLAUDE.md", "codex": "AGENTS.md", "copilot": "copilot-instructions.md"}
MASTER = "name: master\nextends: [engineer]\ndisclosure:\n  skills: [pkg-skill, fold-tasks]\n"
REFUSAL = "unknown front door skill fold-tasks; nearest: fold-notes"


def _skill(package: Path, name: str) -> Path:
    return _write(package / "skills" / name / "SKILL.md", f"---\nname: {name}\ndescription: Folds\n---\n").parent


@pytest.fixture
def deleted(doctrine_world: dict[str, Path]) -> Path:
    """The package folder after it dropped fold-tasks, which the bundle's master profile still lists."""
    package = doctrine_world["package"]
    _skill(package, "fold-notes")
    shutil.rmtree(_skill(package, "fold-tasks"))
    _write(doctrine_world["profiles"] / "master" / "profile.yml", MASTER)
    _commit(doctrine_world["bundle"], "master lists a deleted skill")
    return package


def _live(target: str = "claude") -> Path | None:
    from scripts.profiles import render

    return render.render(target, "master")


@pytest.mark.feature("profile-missing-skill-live-render")
@pytest.mark.parametrize("target", sorted(PERSONAS))
def test_a_live_master_home_that_names_a_deleted_skill_gets_its_instruction_file_and_the_report(
    deleted: Path, capsys: pytest.CaptureFixture[str], target: str
) -> None:
    home = _live(target)

    assert home is not None
    persona = (home / PERSONAS[target]).read_text()
    assert "PACKAGE ROLE MARKER" in persona
    assert "/pkg-skill" in persona and "/fold-tasks" not in persona
    assert (home / "skills" / "pkg-skill" / "SKILL.md").is_file()
    assert not (home / "skills" / "fold-tasks").exists()
    warned = [line for line in capsys.readouterr().err.splitlines() if "fold-tasks" in line]
    assert len(warned) == 1
    assert warned[0].startswith("WARNING: profile master: unknown front door skill fold-tasks; nearest: fold-notes")


@pytest.mark.feature("profile-missing-skill-live-render")
@pytest.mark.parametrize("target", ["claude", "codex"])
def test_the_binding_record_keeps_the_missing_skill_and_never_claims_it(deleted: Path, target: str) -> None:
    home = _live(target)

    assert home is not None
    bound = json.loads((home / ".profile-binding.json").read_text())
    assert "pkg-skill" in bound["skills"] and "fold-tasks" not in bound["skills"]
    assert list(bound["missing_skills"]) == ["fold-tasks"]
    assert bound["missing_skills"]["fold-tasks"].startswith("fold-notes")


@pytest.mark.feature("profile-missing-skill-live-render")
def test_a_fresh_home_reports_again_until_the_skill_is_back(deleted: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert _live() is not None
    capsys.readouterr()

    assert _live() is None
    assert "fold-tasks" in capsys.readouterr().err

    _skill(deleted, "fold-tasks")
    home = _live()
    assert home is not None
    assert (home / "skills" / "fold-tasks" / "SKILL.md").is_file()
    assert "missing_skills" not in json.loads((home / ".profile-binding.json").read_text())
    assert "fold-tasks" not in capsys.readouterr().err


@pytest.mark.feature("profile-missing-skill-live-render")
@pytest.mark.parametrize("target", sorted(PERSONAS))
def test_the_strict_render_still_refuses_even_over_a_live_home(deleted: Path, target: str) -> None:
    from scripts.profiles import doctrine, render

    strict = {"claude": render.render_claude, "codex": render.render_codex, "copilot": render.render_copilot}[target]
    with pytest.raises(doctrine.DoctrineError, match=REFUSAL):
        strict("master")
    assert _live(target) is not None
    with pytest.raises(doctrine.DoctrineError, match=REFUSAL):
        strict("master")


@pytest.mark.feature("profile-missing-skill-live-render")
def test_the_persona_preview_still_refuses(deleted: Path, tmp_path: Path) -> None:
    from scripts.profiles import doctrine, render

    with pytest.raises(doctrine.DoctrineError, match=REFUSAL):
        render.persona("master", tmp_path / "scratch")


@pytest.mark.feature("profile-missing-skill-live-render")
@pytest.mark.parametrize("target", sorted(PERSONAS))
def test_the_doctrine_check_fails_a_home_rendered_without_a_named_skill(
    deleted: Path, capsys: pytest.CaptureFixture[str], target: str
) -> None:
    from scripts.profiles import doctrine

    home = _live(target)
    assert home is not None

    assert doctrine.main(["check", "--home", str(home)]) == 1
    faults = [line for line in capsys.readouterr().out.splitlines() if line.startswith("FAULT")]
    assert len(faults) == 1
    assert faults[0].startswith(f"FAULT: {REFUSAL}")


@pytest.mark.feature("profile-missing-skill-live-render")
def test_a_rules_refresh_of_a_live_home_leaves_the_missing_skill_out(deleted: Path) -> None:
    from scripts.profiles import render
    from scripts.targets import claude_target

    home = _live()
    assert home is not None
    claude_target.refresh_rules(home / "rules", home / "CLAUDE.md", home / "CLAUDE.local.md", dry_run=False)

    renewed = render.profile_dir("master")
    assert renewed is not None and renewed / "claude" != home
    assert "PACKAGE ROLE MARKER" in (renewed / "claude" / "CLAUDE.md").read_text()
