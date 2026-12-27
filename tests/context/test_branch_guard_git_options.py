import subprocess
from pathlib import Path

import pytest

from hooks.context import branch_guard
from hooks.context.branch_guard import check_branch_guard, check_commit_on_main
from hooks.hook_manager import BlockAction
from scripts.feature_checks import branch_git_options
from scripts.swarm import fresh_proof

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("outside_a_guarded_repository")]

SESSION = "git-options"
CREATING = ("switch -c x", "switch -q -c x", "checkout -b x", "branch x")
REFUSED = (
    ("push origin main", "Pushing directly to main/master"),
    ("push origin HEAD:master", "Pushing directly to main/master"),
    ("merge main", "Direct merge"),
    ("rebase main", "Rebasing onto bare main/master"),
    ("branch -D main", "Deleting main/master"),
    ("reset --hard main", "Resetting main/master"),
    ("push --force origin dev", "Force push is blocked"),
    ("push -f origin dev", "Force push is blocked"),
    ("push --force-with-lease origin dev", "Force push .with lease."),
    ("push origin --tags", "Pushing tags"),
    ("tag v1.2.3", "Git tagging"),
    *((creating, "agent branch creation is disabled") for creating in CREATING),
)


@pytest.fixture(autouse=True)
def _disable_bypass_lookup(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENTIHOOKS_DISABLE_BYPASS_LOOKUP", "1")


def _check(command: str) -> None:
    check_branch_guard({"tool_input": {"command": command}, "session_id": SESSION})


def _repository(folder: Path, branch: str) -> Path:
    folder.mkdir()
    identity = ["-c", "user.name=x", "-c", "user.email=x@example.com"]
    subprocess.run(["git", "init", "-q", "-b", branch], cwd=folder, check=True)
    subprocess.run(["git", *identity, "commit", "-q", "--allow-empty", "-m", "x"], cwd=folder, check=True)
    return folder


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    _repository(tmp_path / "on-main", "main")
    _repository(tmp_path / "on master", "master")
    _repository(tmp_path / "on-dev", "dev")
    monkeypatch.setenv("REPOSITORIES", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    return tmp_path


def _commit(command: str, cwd: Path) -> None:
    check_commit_on_main({"tool_input": {"command": command}, "cwd": str(cwd), "session_id": SESSION})


@pytest.mark.feature("branch-guard-git-own-options")
@pytest.mark.parametrize("git", ["git -C /repo", "git -c user.name=x"])
@pytest.mark.parametrize(("arguments", "refusal"), REFUSED)
def test_each_refusal_holds_behind_an_option_of_git(git: str, arguments: str, refusal: str) -> None:
    with pytest.raises(BlockAction, match=refusal):
        _check(f"{git} {arguments}")


@pytest.mark.feature("branch-guard-git-own-options")
@pytest.mark.parametrize(
    "command",
    [
        "git -C 'my repo' push origin main",
        "git -c 'user.name=A B' push origin main",
        "git -C /a -C b push origin main",
        "git -C /repo -c user.name=x push origin main",
        "git --git-dir /repo/.git push origin main",
        "git --git-dir=/repo/.git --work-tree=/repo push origin main",
        "git --work-tree /repo push origin main",
        "git --namespace x push origin main",
        "git --config-env user.name=NAME push origin main",
        "git --attr-source HEAD push origin main",
        "git --no-pager push origin main",
        "git -P -C /repo push origin main",
        "/usr/bin/git -C /repo push origin main",
        "sudo git -C /repo push origin main",
        "GIT_TRACE=1 git -C /repo push origin main",
        "ls | xargs -I{} git -C {} push origin main",
        "git status && git -C /repo push origin main",
        "git fetch origin\ngit -C /repo push origin main",
        "bash -c 'git -C /repo push origin main'",
        "git -C /repo push origin main # don't",
        "cd /repo;git -C /repo push origin main # don't",
    ],
)
def test_every_option_form_is_skipped(command: str) -> None:
    with pytest.raises(BlockAction, match="Pushing directly to main/master"):
        _check(command)


@pytest.mark.feature("branch-guard-git-own-options")
@pytest.mark.parametrize("git", ["git", "git -C /repo", "git -C 'my repo'", "git -c user.name=x"])
@pytest.mark.parametrize(
    "arguments",
    [
        "",
        "status",
        "push origin HEAD:dev",
        "push -u origin my-task",
        "merge origin/main",
        "rebase origin/dev",
        "branch --show-current",
        "branch -D my-task",
        "reset --hard origin/dev",
        "tag --list",
        "switch dev",
        "checkout main",
        "log --oneline main..dev",
        "diff main",
        "pull origin main",
        "commit -m 'git push origin main'",
    ],
)
def test_a_command_the_guard_allows_passes_with_the_same_options(git: str, arguments: str) -> None:
    _check(f"{git} {arguments}")


@pytest.mark.feature("branch-guard-git-own-options")
@pytest.mark.parametrize(
    "command",
    [
        "git -C",
        "git -c",
        "git --help tag",
        "git --exec-path tag",
        "grep -r git -C 3 tag",
        "echo git -C /repo push origin main",
        "git -C /repo diff main && git reset",
        "git -C /repo log main; git merge",
        'gh issue comment 5 --body "git -C /repo push origin main"',
        "git -C /repo status # don't",
    ],
)
def test_a_command_that_runs_no_refused_git_call_passes(command: str) -> None:
    _check(command)


@pytest.mark.feature("branch-guard-git-own-options")
def test_the_branch_signal_opens_a_new_branch_behind_an_option(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[str] = []

    def signal(session_id: str) -> bool:
        asked.append(session_id)
        return True

    monkeypatch.setattr(branch_guard, "_has_branch_signal", signal)
    for arguments in CREATING:
        _check(f"git -C /repo {arguments}")
    assert asked == [SESSION] * len(CREATING)


@pytest.mark.feature("branch-guard-git-own-options")
@pytest.mark.parametrize(
    ("command", "cwd", "branch"),
    [
        ("git commit -m x", "on-main", "main"),
        ("git -C {home}/on-main commit -m x", "on-dev", "main"),
        ("git -C '{home}/on master' commit -m x", "on-dev", "master"),
        ("git -C ../on-main commit -m x", "on-dev", "main"),
        ("git -C .. -C on-main commit -m x", "on-dev", "main"),
        ("git -C ~/on-main commit -m x", "on-dev", "main"),
        ("git -C $REPOSITORIES/on-main commit -m x", "on-dev", "main"),
        ("git --git-dir={home}/on-main/.git commit -m x", "on-dev", "main"),
        ("git --git-dir {home}/on-main/.git --work-tree {home}/on-dev commit -m x", "on-dev", "main"),
        ("git -c user.name=x commit -m x", "on-main", "main"),
        ("cd {home}/on-dev && git -C ../on-main commit -m x", ".", "main"),
        ("bash -c 'git -C {home}/on-main commit -m x'", "on-dev", "main"),
        ("git -C {home}/on-dev commit -m x && git -C {home}/on-main commit -m x", "on-dev", "main"),
        ("git commit -m x && git -C {home}/on-main commit -m x", "on-dev", "main"),
        ("git -C {home}/on-main commit -m x # don't", "on-dev", "main"),
    ],
)
def test_a_commit_is_refused_on_a_protected_branch_of_the_named_folder(
    home: Path, command: str, cwd: str, branch: str
) -> None:
    with pytest.raises(BlockAction, match=f"git commit on '{branch}' branch"):
        _commit(command.format(home=home), home / cwd)


@pytest.mark.feature("branch-guard-git-own-options")
@pytest.mark.parametrize(
    ("command", "cwd"),
    [
        ("git commit -m x", "on-dev"),
        ("git -C {home}/on-dev commit -m x", "on-main"),
        ("git -c user.name=x commit -m x", "on-dev"),
        ("git --git-dir={home}/on-dev/.git commit -m x", "on-dev"),
        ("git -C {home}/missing commit -m x", "on-main"),
        ("git -C {home}/on-main log --grep commit", "on-main"),
        ("git -C {home}/on-main status", "on-main"),
    ],
)
def test_a_commit_passes_when_the_named_folder_is_on_another_branch(home: Path, command: str, cwd: str) -> None:
    _commit(command.format(home=home), home / cwd)


@pytest.mark.feature("branch-guard-git-own-options")
def test_the_registered_check_passes_also_under_a_signal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(branch_guard, "_has_branch_signal", lambda session_id: True)
    assert fresh_proof.CHECKS["branch-git-options"] is branch_git_options.read_past_git_options
    assert branch_git_options.read_past_git_options() is True


@pytest.mark.feature("branch-guard-git-own-options")
@pytest.mark.parametrize("guard", ["check_branch_guard", "check_commit_on_main"])
def test_the_check_fails_once_a_guard_misses_a_refusal(guard: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(branch_guard, guard, lambda payload: None)
    assert branch_git_options.read_past_git_options() is False


@pytest.mark.feature("branch-guard-git-own-options")
def test_the_check_fails_once_every_command_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(payload: dict[str, object]) -> None:
        raise BlockAction("refused")

    monkeypatch.setattr(branch_guard, "check_branch_guard", refuse)
    assert branch_git_options.read_past_git_options() is False


@pytest.mark.parametrize("form", ["literal", "environment", "assigned"])
def test_audit_commit_in_a_named_folder_on_main_is_refused(
    home: Path, monkeypatch: pytest.MonkeyPatch, form: str
) -> None:
    command, folder = "git -C $W commit -m x", home / "on-main"
    if form == "literal":
        command = f"true; {command.replace('$W', str(folder))}"
    elif form == "environment":
        monkeypatch.setenv("W", str(folder))
        command = f"true; {command}"
    else:
        command = f"W={folder}; {command}"
    with pytest.raises(BlockAction, match="git commit on 'main' branch"):
        _commit(command, home / "on-dev")


@pytest.mark.parametrize("form", ["literal", "assigned"])
def test_audit_commit_after_a_later_cd_into_main_is_refused(home: Path, form: str) -> None:
    folder = home / "on-main"
    command = f"true; cd {folder} && git commit -m x" if form == "literal" else f"W={folder}; cd $W && git commit -m x"
    with pytest.raises(BlockAction, match="git commit on 'main' branch"):
        _commit(command, home / "on-dev")


@pytest.mark.parametrize("command", ["true; git push origin main", "B=main; git push origin $B"])
def test_audit_push_to_main_is_refused(command: str) -> None:
    with pytest.raises(BlockAction, match="Pushing directly to main/master"):
        _check(command)
