"""The branch guard reads a folder or a branch the command puts in a variable, and a folder a later cd enters."""

import subprocess
from pathlib import Path

import pytest

from hooks.context import branch_guard
from hooks.context.branch_guard import check_branch_guard, check_commit_on_main
from hooks.hook_manager import BlockAction
from scripts.feature_checks import branch_set_variables
from scripts.swarm import fresh_proof

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("outside_a_guarded_repository")]


def _repository(folder: Path, branch: str) -> None:
    folder.mkdir()
    identity = ["-c", "user.name=x", "-c", "user.email=x@example.com"]
    subprocess.run(["git", "init", "-q", "-b", branch], cwd=folder, check=True)
    subprocess.run(["git", *identity, "commit", "-q", "--allow-empty", "-m", "x"], cwd=folder, check=True)


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    _repository(tmp_path / "on-main", "main")
    _repository(tmp_path / "on-dev", "dev")
    monkeypatch.setenv("ON_MAIN", str(tmp_path / "on-main"))
    monkeypatch.setenv("AGENTIHOOKS_DISABLE_BYPASS_LOOKUP", "1")
    return tmp_path


def _commit(command: str, cwd: Path) -> None:
    check_commit_on_main({"tool_input": {"command": command}, "cwd": str(cwd), "session_id": "set-variables"})


def _check(command: str) -> None:
    check_branch_guard({"tool_input": {"command": command}, "session_id": "set-variables"})


@pytest.mark.parametrize(
    "command",
    [
        "true; git -C {home}/on-main commit -m x",
        "true; git -C $ON_MAIN commit -m x",
        "W={home}/on-main; git -C $W commit -m x",
        "true; cd {home}/on-main && git commit -m x",
        "true; cd $ON_MAIN && git commit -m x",
        "W={home}/on-main; cd $W && git commit -m x",
        'W={home}/on-main && cd "$W" && git commit -m x',
        "export W={home}\ncd ${{W}}/on-main\ngit commit -m x",
        "cd {home} && cd on-main && git commit -m x",
        "cd {home}/on-main && true && cd - && cd - && git commit -m x",
        "W={home}/on-main; (cd $W && git commit -m x)",
        "W={home}/on-main; cd $W && git -c user.name=x commit -m x",
        "W={home}/on-main; bash -c 'cd '$W' && git commit -m x'",
        "cd {home} && git -C on-main commit -m x",
    ],
)
@pytest.mark.feature("guards-read-set-variables")
def test_a_commit_is_refused_in_a_folder_on_main_the_command_enters(home: Path, command: str) -> None:
    with pytest.raises(BlockAction, match="git commit on 'main' branch"):
        _commit(command.format(home=home), home / "on-dev")


@pytest.mark.parametrize(
    "command",
    [
        "W={home}/on-dev; cd $W && git commit -m x",
        "W={home}/on-main; echo $W; git commit -m x",
        "(cd {home}/on-main && git status); git commit -m x",
        "true; cd {home}/missing && git commit -m x",
        "true; cd {home}/on-main && git log --grep commit",
        "W={home}/on-main; cd $W && git commit -m 'x",
    ],
)
@pytest.mark.feature("guards-read-set-variables")
def test_a_commit_passes_outside_main_or_in_a_command_nobody_can_read(home: Path, command: str) -> None:
    _commit(command.format(home=home), home / "on-dev")


@pytest.mark.parametrize(
    ("command", "refusal"),
    [
        ("true; git push origin main", "Pushing directly to main/master"),
        ("B=main; git push origin $B", "Pushing directly to main/master"),
        ('B=main && git push origin "$B"', "Pushing directly to main/master"),
        ("B=main; git push origin HEAD:${B}", "Pushing directly to main/master"),
        ("B=main; git merge $B", "Direct merge"),
        ("B=master; git reset --hard $B", "Resetting main/master"),
        ("F=--force; git push $F origin dev", "Force push is blocked"),
        ("T=--tags; git push origin $T", "Pushing tags"),
        ("C=push.followTags=true; git -c $C push origin dev", "Pushing tags"),
    ],
)
@pytest.mark.feature("guards-read-set-variables")
def test_a_command_is_refused_with_its_branch_or_option_in_a_variable(command: str, refusal: str) -> None:
    with pytest.raises(BlockAction, match=refusal):
        _check(command)


@pytest.mark.parametrize(
    "command",
    [
        "B=origin/main; git merge $B",
        "B=main; git log $B",
        "B=main; git merge '$B'",
        "B=main; git merge $B 'x",
        "M='git push origin main'; gh issue comment 1 --body \"$M\"",
    ],
)
@pytest.mark.feature("guards-read-set-variables")
def test_a_variable_that_names_no_refused_command_passes(command: str) -> None:
    _check(command)


@pytest.mark.feature("guards-read-set-variables")
def test_the_registered_check_passes_also_under_a_signal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(branch_guard, "_has_branch_signal", lambda session_id: True)
    assert fresh_proof.CHECKS["branch-set-variables"] is branch_set_variables.read
    assert branch_set_variables.read() is True


@pytest.mark.parametrize("guard", ["check_branch_guard", "check_commit_on_main"])
@pytest.mark.feature("guards-read-set-variables")
def test_the_check_fails_once_a_guard_misses_a_refusal(guard: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(branch_guard, guard, lambda payload: None)
    assert branch_set_variables.read() is False


@pytest.mark.parametrize(
    "message",
    ["another guard", "Pushing directly to main/master is blocked. git commit on 'main' branch is not allowed."],
)
@pytest.mark.feature("guards-read-set-variables")
def test_the_check_fails_once_every_command_is_refused(monkeypatch: pytest.MonkeyPatch, message: str) -> None:
    def refuse(payload: dict[str, object]) -> None:
        raise BlockAction(message)

    monkeypatch.setattr(branch_guard, "check_branch_guard", refuse)
    assert branch_set_variables.read() is False
