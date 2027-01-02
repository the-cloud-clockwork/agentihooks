"""The live check of the shipped canary cases sees a folder outside the package, an empty one and a lost stand in."""

import shutil
from pathlib import Path

import pytest

from scripts.doctrine import canary
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


def _passes() -> bool:
    return fresh_proof.CHECKS["canary-cases-ship"]()


@pytest.mark.feature("doctrine-canary")
def test_the_check_holds_on_the_cases_of_the_package() -> None:
    assert _passes() is True


@pytest.mark.feature("doctrine-canary")
@pytest.mark.parametrize("lost", ["*.yaml", canary.BROWSER, canary.HANDOFF])
def test_the_check_fails_once_a_file_of_a_play_is_lost(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, lost: str
) -> None:
    shutil.copytree(canary.CASES, tmp_path / "canaries")
    monkeypatch.setattr(canary, "__file__", str(tmp_path / "canary.py"))
    monkeypatch.setattr(canary, "CASES", tmp_path / "canaries")
    assert _passes() is True
    for path in (tmp_path / "canaries").glob(lost):
        path.unlink()
    assert _passes() is False


@pytest.mark.feature("doctrine-canary")
def test_the_check_fails_on_cases_outside_the_package(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    shutil.copytree(canary.CASES, tmp_path / "canaries")
    monkeypatch.setattr(canary, "CASES", tmp_path / "canaries")
    assert _passes() is False
