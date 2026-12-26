"""The fresh session check that the doctrine check finds the skills of the plain Codex home."""

from pathlib import Path

import pytest

from scripts.feature_checks import doctrine_codex_skills
from scripts.profiles import doctrine_check
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("profile-doctrine-check")
def test_the_registered_check_passes_in_a_new_process() -> None:
    assert fresh_proof.CHECKS["doctrine-check-codex-skills"] is doctrine_codex_skills.read
    assert doctrine_codex_skills.read() is True


@pytest.mark.feature("profile-doctrine-check")
@pytest.mark.parametrize(
    ("name", "broken", "expected"),
    [
        ("_skill_folder", None, True),
        ("_skill_folder", lambda home, name: home / "skills" / name, False),
        ("_link_faults", lambda *_: [], False),
    ],
)
def test_the_check_fails_once_the_shared_folder_is_not_read_or_a_real_fault_is_hidden(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, name: str, broken: object, expected: bool
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    if broken is not None:
        monkeypatch.setattr(doctrine_check, name, broken)
    assert doctrine_codex_skills.played(tmp_path) is expected


@pytest.mark.feature("profile-doctrine-check")
def test_the_check_writes_nothing_outside_its_folder(tmp_path: Path) -> None:
    assert doctrine_codex_skills.played(tmp_path / "elsewhere") is False
    assert not (tmp_path / "elsewhere").exists()
