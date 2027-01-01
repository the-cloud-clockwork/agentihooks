"""The fresh session check that a front door skill with roles is listed only for those roles."""

import shutil
from pathlib import Path

import pytest

from scripts.feature_checks import front_door_skill_roles as check
from scripts.swarm import fresh_proof


@pytest.fixture(scope="module")
def homes(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    return check.rendered(tmp_path_factory.mktemp("homes"))


@pytest.mark.feature("front-door-skills-by-role-check")
def test_the_check_passes_on_this_package() -> None:
    assert fresh_proof.CHECKS["front-door-skills-by-role"]() is True


@pytest.mark.feature("front-door-skills-by-role-check")
@pytest.mark.parametrize(
    ("role", "skill", "there"),
    [
        (check.OTHER, check.SCOPED, True),
        ("master", check.SCOPED, False),
        ("cicd", check.SCOPED, False),
        (check.OTHER, check.COMMON, False),
    ],
)
def test_the_check_fails_once_one_home_lists_the_wrong_skills(
    homes: dict[str, Path], tmp_path: Path, role: str, skill: str, there: bool
) -> None:
    assert check.by_role(homes)
    damaged = tmp_path / role
    shutil.copytree(homes[role], damaged, symlinks=True)
    listed = damaged / "skills" / skill / "SKILL.md"
    if there:
        listed.parent.mkdir(exist_ok=True)
        listed.write_text("")
    else:
        listed.unlink()
    assert check.by_role({**homes, role: damaged}) is False
