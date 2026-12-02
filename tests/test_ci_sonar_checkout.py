import os
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml


def _sonar_steps() -> list[dict[str, Any]]:
    root = Path(__file__).resolve().parents[1]
    return yaml.safe_load((root / ".github/workflows/test.yml").read_text())["jobs"]["sonar"]["steps"]


def _history_step() -> dict[str, Any]:
    return next(
        step for step in _sonar_steps() if step.get("name") == "Fetch complete Sonar history for the pull request"
    )


def _git(directory: Path, *args: str) -> str:
    return subprocess.check_output(["git", "-C", str(directory), *args], text=True, stderr=subprocess.PIPE).strip()


@pytest.fixture
def histories(tmp_path: Path) -> tuple[Path, Path, str, str]:
    repository = tmp_path / "repository"
    repository.mkdir()
    _git(repository, "init", "-b", "dev")
    _git(repository, "config", "user.name", "Checkout proof")
    _git(repository, "config", "user.email", "checkout@example.invalid")
    source = repository / "source.py"
    source.write_text("old = 1\n")
    _git(repository, "add", ".")
    _git(repository, "commit", "-m", "Add original source")
    base = _git(repository, "rev-parse", "HEAD")
    _git(repository, "checkout", "-b", "feature")
    source.write_text("old = 1\nnew = 2\n")
    _git(repository, "commit", "-am", "Add pull request source")
    _git(repository, "checkout", "-b", "scan", "dev")
    _git(repository, "merge", "--no-ff", "feature", "-m", "Merge pull request")
    scan = _git(repository, "rev-parse", "HEAD")
    _git(repository, "checkout", "dev")
    (repository / "target.txt").write_text("new target commit\n")
    _git(repository, "add", ".")
    _git(repository, "commit", "-m", "Advance target")
    _git(repository, "branch", "unrelated")
    _git(repository, "tag", "unrelated-tag")
    shallow = tmp_path / "shallow"
    shallow.mkdir()
    _git(shallow, "init")
    _git(shallow, "remote", "add", "origin", repository.as_uri())
    _git(shallow, "fetch", "--no-tags", "--depth=1", "origin", scan)
    _git(shallow, "checkout", "--detach", "FETCH_HEAD")
    full = tmp_path / "full"
    subprocess.run(["git", "clone", repository.as_uri(), str(full)], check=True, capture_output=True)
    _git(full, "checkout", "--detach", scan)
    return shallow, full, scan, base


@pytest.mark.feature("sonar-checkout-required-history")
def test_pr_checkout_preserves_full_blame_and_target_without_unrelated_refs(
    histories: tuple[Path, Path, str, str],
) -> None:
    shallow, full, scan, base = histories
    assert _git(shallow, "rev-parse", "--is-shallow-repository") == "true"
    subprocess.run(
        ["bash", "-e", "-o", "pipefail", "-c", _history_step()["run"]],
        cwd=shallow,
        env={**os.environ, "BASE_REF": "dev", "GITHUB_SHA": scan},
        check=True,
        capture_output=True,
        text=True,
    )
    assert _git(shallow, "rev-parse", "HEAD") == scan
    assert _git(shallow, "rev-parse", "--is-shallow-repository") == "false"
    assert _git(shallow, "for-each-ref", "--format=%(refname)").splitlines() == ["refs/remotes/origin/dev"]
    assert _git(shallow, "rev-parse", "origin/dev") == _git(full, "rev-parse", "origin/dev")
    assert _git(shallow, "merge-base", "HEAD", "origin/dev") == base
    assert _git(shallow, "diff", "--no-renames", "--unified=0", base, "HEAD") == _git(
        full, "diff", "--no-renames", "--unified=0", base, "HEAD"
    )
    assert _git(shallow, "blame", "--line-porcelain", "HEAD", "--", "source.py") == _git(
        full, "blame", "--line-porcelain", "HEAD", "--", "source.py"
    )


@pytest.mark.feature("sonar-checkout-required-history")
def test_history_fetch_is_pr_only_and_checkout_keeps_event_revision() -> None:
    checkout = next(step for step in _sonar_steps() if step.get("uses") == "actions/checkout@v4")
    assert checkout["with"]["ref"] == "${{ github.sha }}"
    assert checkout["with"]["fetch-depth"] == "${{ github.event_name == 'pull_request' && 1 || 0 }}"
    assert _history_step()["if"] == "github.event_name == 'pull_request'"
    assert _history_step()["env"]["BASE_REF"] == "${{ github.base_ref }}"
