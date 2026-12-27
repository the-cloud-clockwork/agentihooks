from collections.abc import Callable
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import pytest

from scripts.feature_checks import prepare_own_repository
from scripts.swarm import fresh_proof, publish

pytestmark = pytest.mark.unit


@pytest.mark.feature("prepare-worktree-of-the-task")
def test_registered_repository_check_passes_and_removes_its_fixtures(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    scratch = tmp_path / "fixtures"
    scratch.mkdir()
    monkeypatch.setattr(prepare_own_repository, "TemporaryDirectory", partial(TemporaryDirectory, dir=scratch))

    assert fresh_proof.CHECKS["prepare-own-repository"]()
    assert list(scratch.iterdir()) == []


@pytest.mark.feature("prepare-worktree-of-the-task")
@pytest.mark.parametrize("broken", ["local-folder", "recorded-repository", "external-territory"])
def test_repository_check_rejects_broken_selection(monkeypatch: pytest.MonkeyPatch, broken: str) -> None:
    original: Callable[[dict[str, Any], str], list[Path]] = publish.named_repositories

    def selected(task: dict[str, Any], repo: str) -> list[Path]:
        if broken == "local-folder" and task.get("territory") == [".github/workflows/proofs.yml"]:
            return list(publish.checkouts_named(".github", repo))
        if broken == "recorded-repository" and task.get("branch_repo"):
            return []
        if broken == "external-territory" and "agentihooks-bundle/profiles" in task.get("territory", []):
            return []
        return original(task, repo)

    monkeypatch.setattr(publish, "named_repositories", selected)

    assert not fresh_proof.CHECKS["prepare-own-repository"]()
