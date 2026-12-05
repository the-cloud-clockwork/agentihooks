from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts.ci_changelog_fragments import grade

pytestmark = pytest.mark.unit


def _git(root: Path, *args: str) -> str:
    return subprocess.check_output(["git", *args], cwd=root, text=True, stderr=subprocess.STDOUT).strip()


def _commit(root: Path, name: str) -> str:
    (root / "changelog.d" / f"{name}.md").write_text(f"### Fixed\n\n- {name}.\n")
    _git(root, "add", ".")
    _git(root, "commit", "-qm", name)
    return _git(root, "rev-parse", "HEAD")


def _run_step(step: dict[str, Any], cwd: Path, env: dict[str, str], event: str) -> None:
    step_env = {
        key: str(value).replace("${{ github.event.pull_request.base.sha }}", event)
        for key, value in step.get("env", {}).items()
    }
    result = subprocess.run(
        ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", step["run"]],
        cwd=cwd,
        env={**os.environ, **env, **step_env},
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def _checkout(tmp_path: Path, *, advanced: bool, wrong: bool = False) -> tuple[Path, Path, str]:
    origin, seed = tmp_path / "origin.git", tmp_path / "seed"
    _git(tmp_path, "init", "-q", "--bare", "-b", "dev", str(origin))
    _git(tmp_path, "init", "-q", "-b", "dev", str(seed))
    _git(seed, "config", "user.name", "test")
    _git(seed, "config", "user.email", "test@example.test")
    _git(seed, "remote", "add", "origin", str(origin))
    (seed / "changelog.d").mkdir()
    event = _commit(seed, "README")
    _git(seed, "push", "-q", "origin", "dev")
    workspace, runner = tmp_path / "workspace", tmp_path / "runner"
    workspace.mkdir()
    runner.mkdir()
    _git(tmp_path, "clone", "-q", "--no-local", str(origin), str(workspace / "provenance-grader"))
    _git(seed, "checkout", "-qb", "topic")
    _commit(seed, "topic")
    if wrong:
        _commit(seed, "wrong")
    _git(seed, "checkout", "-q", "dev")
    parent = _commit(seed, "landed") if advanced else event
    _git(seed, "merge", "-q", "--no-ff", "--no-edit", "topic")
    merge = _git(seed, "rev-parse", "HEAD")
    _git(seed, "push", "-q", "origin", "HEAD:refs/pull/1/merge")
    env = {"RUNNER_TEMP": str(runner), "GITHUB_WORKSPACE": str(workspace), "GITHUB_SHA": merge}
    root = Path(__file__).resolve().parents[1]
    steps = yaml.safe_load((root / ".github/workflows/test.yml").read_text())["jobs"]["select"]["steps"]
    head = next(step for step in steps if step.get("name") == "Check out the head from the protected checkout")
    base = next(step for step in steps if step.get("name") == "Check out the admission base")
    _run_step(head, tmp_path, env, event)
    _run_step(base, workspace, env, event)
    assert _git(workspace, "rev-parse", "HEAD^1") == parent
    return runner / "base", workspace, parent


@pytest.mark.feature("pr-admission-base-first-parent")
def test_admission_excludes_fragments_landed_after_the_event_base(tmp_path: Path) -> None:
    base, head, parent = _checkout(tmp_path, advanced=True)
    assert grade(base, head, "topic", True) == (["changelog.d/topic.md"], [])
    assert _git(base, "rev-parse", "HEAD") == parent


@pytest.mark.feature("pr-admission-base-first-parent")
def test_admission_still_rejects_another_branch_fragment(tmp_path: Path) -> None:
    base, head, parent = _checkout(tmp_path, advanced=False, wrong=True)
    fragments, problems = grade(base, head, "topic", True)
    assert sorted(fragments) == ["changelog.d/topic.md", "changelog.d/wrong.md"]
    assert problems == [
        "changelog.d/wrong.md: a pull request from the branch topic adds its fragment as changelog.d/topic.md"
    ]
    assert _git(base, "rev-parse", "HEAD") == parent


@pytest.mark.feature("pr-admission-base-first-parent")
def test_admission_keeps_current_dev_pull_requests_green(tmp_path: Path) -> None:
    base, head, parent = _checkout(tmp_path, advanced=False)
    assert grade(base, head, "topic", True) == (["changelog.d/topic.md"], [])
    assert _git(base, "rev-parse", "HEAD") == parent
