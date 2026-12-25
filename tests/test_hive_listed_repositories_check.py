"""The fresh session check that a hive clones the listed repositories and names what it does not hold."""

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest

from scripts.feature_checks import hive_listed_repositories
from scripts.hive import repositories
from scripts.swarm import fresh_proof


@pytest.mark.feature("hive-holds-listed-repositories")
def test_the_check_passes_on_the_code_a_hive_runs() -> None:
    assert fresh_proof.CHECKS["hive-holds-listed-repositories"]() is True


def _no_clone(monkeypatch: pytest.MonkeyPatch) -> None:
    def cloned(repository: repositories.Repository, target: Path, staging: Path) -> None:
        return None

    monkeypatch.setattr(repositories, "_clone", cloned)


def _gone_unread(monkeypatch: pytest.MonkeyPatch) -> None:
    listed = repositories.listed
    monkeypatch.setattr(repositories, "listed", lambda: [replace(row, gone=False) for row in listed()])


def _failure_unnamed(monkeypatch: pytest.MonkeyPatch) -> None:
    clone = repositories._clone

    def quiet(repository: repositories.Repository, target: Path, staging: Path) -> None:
        if repository.name != "absent":
            clone(repository, target, staging)

    monkeypatch.setattr(repositories, "_clone", quiet)


def _folder_unnamed(monkeypatch: pytest.MonkeyPatch) -> None:
    def remote(folder: Path) -> bool:
        return False

    monkeypatch.setattr(repositories, "_no_origin", remote)


def _gone_folder_unnamed(monkeypatch: pytest.MonkeyPatch) -> None:
    def without(folders: list[Path]) -> list[str]:
        return sorted(folder.name for folder in folders if repositories._no_origin(folder))

    monkeypatch.setattr(repositories, "without_remote", without)


@pytest.mark.feature("hive-holds-listed-repositories")
@pytest.mark.parametrize("broken", [_no_clone, _gone_unread, _failure_unnamed, _folder_unnamed, _gone_folder_unnamed])
def test_the_check_fails_once_a_part_of_it_breaks(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, broken: Callable[[pytest.MonkeyPatch], None]
) -> None:
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "another"))
    assert hive_listed_repositories.probe() is True
    broken(monkeypatch)
    assert hive_listed_repositories.probe() is False
