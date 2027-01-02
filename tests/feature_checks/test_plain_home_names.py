"""The fresh session check that a plain home starts inside its limit and names the skills outside its front door."""

import json
import shutil
from collections.abc import Callable
from pathlib import Path

import pytest

from scripts.feature_checks import compiled_home, plain_home_names
from scripts.swarm import fresh_proof


def _override(home: Path, name: str, value: str | None) -> None:
    path = home / "settings.json"
    settings = json.loads(path.read_text())
    held = {**settings["skillOverrides"], name: value}
    settings["skillOverrides"] = {key: kept for key, kept in held.items() if kept is not None}
    path.write_text(json.dumps(settings))


def _longer(home: Path) -> None:
    (home / "CLAUDE.md").write_text("x" * (compiled_home.START_LIMIT + 1))


def _empty(home: Path) -> None:
    (home / "CLAUDE.md").write_text("")


def _unnamed(home: Path) -> None:
    _override(home, plain_home_names.OTHER, None)


def _off(home: Path) -> None:
    _override(home, plain_home_names.OTHER, "off")


def _front_named(home: Path) -> None:
    _override(home, plain_home_names.FRONT, "name-only")


def _other_gone(home: Path) -> None:
    (home / "skills" / plain_home_names.OTHER / "SKILL.md").unlink()


def _front_gone(home: Path) -> None:
    shutil.rmtree(home / "skills" / plain_home_names.FRONT)


@pytest.fixture(scope="module")
def home(tmp_path_factory: pytest.TempPathFactory) -> Path:
    place = tmp_path_factory.mktemp("plain")
    return compiled_home.rendered(place, True, plain_home_names.planted()) / "claude"


@pytest.mark.feature("plain-home-session-check")
def test_the_registered_check_passes_on_this_package() -> None:
    assert fresh_proof.CHECKS["plain-home-names-other-skills"]() is True


@pytest.mark.feature("plain-home-session-check")
@pytest.mark.parametrize("damage", [_longer, _empty, _unnamed, _off, _front_named, _other_gone, _front_gone])
def test_the_check_fails_once_the_plain_home_is_wrong(
    home: Path, tmp_path: Path, damage: Callable[[Path], None]
) -> None:
    copy = tmp_path / "claude"
    for name in ("CLAUDE.md", "settings.json"):
        copy.mkdir(exist_ok=True)
        shutil.copy(home / name, copy / name)
    for name in (plain_home_names.FRONT, plain_home_names.OTHER):
        shutil.copytree(home / "skills" / name, copy / "skills" / name)
    assert plain_home_names.holds(copy)
    damage(copy)
    assert not plain_home_names.holds(copy)
