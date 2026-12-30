"""The check before a push refuses a change of the protected executor that breaks the runner policy."""

import subprocess
import sys
from collections.abc import Callable
from importlib import import_module
from pathlib import Path

import pytest

from scripts import ci_prepush, ci_runner_classes
from scripts.ci_runner_trust import ACTORS, EXECUTOR_FILE
from tests.test_ci_prepush import _commit, _git, repo

__all__ = ["repo"]

ROOT = Path(__file__).resolve().parents[1]
STEP = "runner policy"
MODULE = "scripts.ci_runner_classes"
CHECK = "scripts/ci_runner_classes.py"
WORKFLOWS = ".github/workflows"
EXECUTOR = f"{WORKFLOWS}/{EXECUTOR_FILE}"
RENDERER = "scripts/ci_executor/steps.py"
CONTRACT = "scripts/ci_runner_trust.py"
GLOBAL_ENV = 'env:\n  FASTMCP_MCP_CAMELCASE_COMPAT: "false"\non:\n'
REFUSED = f"::error::{EXECUTOR_FILE}/execute: only the protected executor job takes its runner from admission\n"
Execute = Callable[[list[str], Path, dict[str, str]], subprocess.CompletedProcess[str]]


@pytest.fixture
def checked(repo: Path) -> Path:
    """A base that holds the policy check and the workflows, table and reasons of this repository."""
    held = [path.relative_to(ROOT).as_posix() for path in sorted((ROOT / WORKFLOWS).iterdir()) if path.is_file()]
    files = {name: (ROOT / name).read_text() for name in (*held, ci_runner_classes.TABLE, ci_runner_classes.REASONS)}
    _commit(repo, {**files, CHECK: "", RENDERER: "", CONTRACT: ""}, "checked")
    _git(repo, "branch", "-f", "base")
    return repo


@pytest.fixture
def only_policy(monkeypatch: pytest.MonkeyPatch) -> Execute:
    """Run the policy step in this process, from the repository root, and take every other step as green."""

    def execute(command: list[str], cwd: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
        if command[2] != MODULE:
            return subprocess.CompletedProcess(command, 0)
        monkeypatch.chdir(cwd)
        return subprocess.CompletedProcess(command, import_module(command[2]).main(command[3:]))

    return execute


def _command(root: Path, grade: Path) -> list[str] | None:
    grade.mkdir(exist_ok=True)
    return dict(ci_prepush.plan(root, "base", grade)).get(STEP)


@pytest.mark.feature("prepush-runner-policy")
def test_a_global_environment_in_the_protected_executor_is_refused_and_passes_once_it_is_gone(
    checked: Path, only_policy: Execute, capsys: pytest.CaptureFixture[str]
) -> None:
    installed = (checked / EXECUTOR).read_text()
    broken = installed.replace("\non:\n", f"\n{GLOBAL_ENV}", 1)
    assert broken != installed
    _commit(checked, {EXECUTOR: broken}, "global environment")
    assert ci_prepush.run(checked, "base", only_policy) == 1
    said = capsys.readouterr().out
    assert REFUSED in said
    assert f"ci_prepush: {STEP} failed; " in said
    assert not ci_prepush.passed(checked)

    _commit(checked, {EXECUTOR: installed.replace("\non:\n", "\n\non:\n", 1)}, "no global environment")
    assert ci_prepush.run(checked, "base", only_policy) == 0
    said = capsys.readouterr().out
    assert "ci_prepush: runner policy\nRunner classes: " in said
    assert " jobs, 0 problems\n" in said
    assert ci_prepush.passed(checked)


@pytest.mark.feature("prepush-runner-policy")
@pytest.mark.parametrize("name", [EXECUTOR, ACTORS, RENDERER, CONTRACT])
def test_a_push_of_the_executor_or_of_what_renders_it_runs_the_existing_check(
    checked: Path, tmp_path: Path, name: str
) -> None:
    _commit(checked, {name: (checked / name).read_text() + "\n"}, "change")

    assert _command(checked, tmp_path / "grade") == [sys.executable, "-m", MODULE]


@pytest.mark.feature("prepush-runner-policy")
def test_a_push_of_other_files_gets_no_step_and_reads_no_hold(
    checked: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse() -> None:
        raise AssertionError("the hold was read")

    monkeypatch.setattr(ci_prepush, "_redis", refuse)
    other = f"{WORKFLOWS}/writer-lock.yml"
    _commit(checked, {other: (checked / other).read_text() + "\n", "docs.txt": "x\n"}, "other files")

    assert _command(checked, tmp_path / "grade") is None


@pytest.mark.feature("prepush-runner-policy")
def test_a_repository_without_the_policy_check_gets_no_step(checked: Path, tmp_path: Path) -> None:
    _git(checked, "rm", "-q", CHECK)
    _commit(checked, {RENDERER: "A = 1\n"}, "change")

    assert _command(checked, tmp_path / "grade") is None


@pytest.mark.feature("prepush-runner-policy")
@pytest.mark.parametrize(("status", "planned"), [("watching", True), ("kept", True), ("retired", False)])
def test_the_step_is_left_out_once_its_hold_is_retired(
    checked: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: str, planned: bool
) -> None:
    from scripts.swarm import hold_expiry
    from tests.store_double import StoreDouble

    redis, name = StoreDouble(), "_runner_classes_step"
    metric = hold_expiry.HOLDS[name].metric
    redis.set(f"{hold_expiry.KEY}:{name}", f'{{"metric": "{metric}", "status": "{status}"}}')
    monkeypatch.setattr(ci_prepush, "_redis", lambda: redis)
    _commit(checked, {RENDERER: "A = 1\n"}, "change")

    assert (_command(checked, tmp_path / "grade") is not None) is planned
