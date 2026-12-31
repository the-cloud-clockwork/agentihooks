"""The fresh session check that the doctrine check and the shared tool server find the skills of the shared folder."""

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from hooks.mcp import _library
from scripts.feature_checks import shared_skills_folder
from scripts.profiles import doctrine, doctrine_check
from scripts.swarm import fresh_proof

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("mcp-sdk")]


@pytest.mark.feature("profile-doctrine-check")
def test_the_registered_check_passes_in_a_new_process() -> None:
    assert fresh_proof.CHECKS["shared-skills-folder"] is shared_skills_folder.read
    assert shared_skills_folder.read() is True


def _own_only(home: Path, name: str) -> Path:
    return home / "skills" / name


@pytest.mark.feature("profile-doctrine-check")
@pytest.mark.parametrize(
    ("owner", "name", "broken", "expected"),
    [
        (doctrine, "skill_folder", None, True),
        (doctrine, "skill_folder", _own_only, False),
        (doctrine_check, "_link_faults", lambda *_: [], False),
        (_library, "read_skills", lambda *_: [], False),
    ],
)
def test_the_check_fails_once_a_reader_misses_the_shared_folder_or_hides_a_real_fault(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    owner: Any,
    name: str,
    broken: Callable[..., Any] | None,
    expected: bool,
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    if broken is not None:
        monkeypatch.setattr(owner, name, broken)
    assert shared_skills_folder.played(tmp_path) is expected


@pytest.mark.feature("profile-doctrine-check")
def test_the_check_writes_nothing_outside_its_folder(tmp_path: Path) -> None:
    assert shared_skills_folder.played(tmp_path / "elsewhere") is False
    assert not (tmp_path / "elsewhere").exists()
