"""The commit guard and the check before a push read the folder git's own options name, in every form of it."""

import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

from hooks.context import branch_guard
from hooks.context.branch_guard import check_branch_guard, check_commit_on_main
from hooks.context.prepush_guard import check_prepush
from hooks.hook_manager import BlockAction
from scripts import ci_prepush
from scripts.feature_checks import branch_git_options

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("outside_a_guarded_repository")]

NAMED = (
    "R={repo}; git -C $R {call}",
    'R={repo} && git -C "$R" {call}',
    "export R={repo}\ngit -C ${{R}} {call}",
    "B={home}; R=$B/{name}; git -C $R {call}",
    "R='{home}/a b'; git -C \"$R/../{name}\" {call}",
    "R={repo}; git --git-dir=$R/.git {call}",
    "R={repo}; git --git-dir $R/.git {call}",
    "git --git-dir {repo}/.git {call}",
    "git --git-dir={repo}/.git {call}",
    "git --work-tree {home} --git-dir {repo}/.git {call}",
    "git -C {home} --git-dir {name}/.git {call}",
    "git --namespace x -C {repo} {call}",
    "git --config-env user.name=HOME -C {repo} {call}",
    "git --attr-source HEAD -C {repo} {call}",
    "git -c user.name=$(whoami) -C {repo} {call}",
    "git -C $FOLDERS/{name} {call}",
    "git -C $PWD/../{name} {call}",
    "bash -c 'R={repo}; git -C $R {call}'",
)
UNREAD = (
    "git -C $UNSET_HERE {call}",
    "git -C $(pwd) {call}",
    'git -C "$(pwd)" {call}',
    "git -C `git rev-parse --show-toplevel` {call}",
    "git -C $(dirname $(pwd)) {call}",
    "R=$(pwd); git -C $R {call}",
    "R=`pwd`; git -C $R {call}",
    "R={repo} git -C $R {call}",
    "for r in a b; do git -C $r {call}; done",
    "git -C ../on-* {call}",
    "git -C {home}/on-[d]ev {call}",
    "git -C {home}/on-{{dev,main}} {call}",
    "git -C ~- {call}",
    "git -C ~+ {call}",
    "git --git-dir $UNSET_HERE/.git {call}",
    "git --git-dir=$(pwd)/.git {call}",
)
CURRENT = (
    "git --work-tree . {call}",
    "git --work-tree=$UNSET_HERE {call}",
    "git --namespace x {call}",
    "git -c user.name=$UNSET_HERE {call}",
    'git -c user.name="$(whoami)" {call}',
)
Check = Callable[[str, Path], None]
Guard = Callable[[dict[str, dict[str, str]]], None]


def _payload(command: str, cwd: Path) -> dict[str, object]:
    return {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(cwd), "session_id": "git-folders"}


def _git(folder: Path, *words: str) -> str:
    return subprocess.run(["git", *words], cwd=folder, check=True, capture_output=True, text=True).stdout.strip()


def _repository(folder: Path, branch: str) -> Path:
    (folder / "scripts" / "ci_prepush").mkdir(parents=True)
    (folder / "scripts" / "ci_prepush" / "__init__.py").write_text("")
    _git(folder, "init", "-q", "-b", branch)
    _git(folder, "config", "user.email", "x@example.com")
    _git(folder, "config", "user.name", "x")
    _git(folder, "commit", "-q", "--allow-empty", "-m", "x")
    return folder


def _pass(folder: Path) -> None:
    ci_prepush.stamp_path(folder).write_text(_git(folder, "rev-parse", "HEAD") + "\n")


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A checkout on main that never passed the prepush check, and one on dev that did."""
    _repository(tmp_path / "on-main", "main")
    _pass(_repository(tmp_path / "on-dev", "dev"))
    (tmp_path / "a b").mkdir()
    monkeypatch.setenv("AGENTIHOOKS_DISABLE_BYPASS_LOOKUP", "1")
    monkeypatch.setenv("FOLDERS", str(tmp_path))
    monkeypatch.setenv("PWD", "/")
    monkeypatch.delenv("UNSET_HERE", raising=False)
    return tmp_path


def _text(form: str, home: Path, name: str, call: str) -> str:
    return form.format(home=home, repo=home / name, name=name, call=call)


def _commit(command: str, cwd: Path) -> None:
    check_commit_on_main(_payload(command, cwd))


def _push(command: str, cwd: Path) -> None:
    check_prepush(_payload(command, cwd))


@pytest.mark.feature("git-guards-read-any-folder-form")
@pytest.mark.parametrize("form", NAMED)
def test_a_commit_is_refused_on_main_in_every_form_of_the_folder(home: Path, form: str) -> None:
    with pytest.raises(BlockAction, match="git commit on 'main' branch"):
        _commit(_text(form, home, "on-main", "commit -m x"), home / "on-dev")


@pytest.mark.feature("git-guards-read-any-folder-form")
@pytest.mark.parametrize("form", NAMED)
def test_a_push_is_graded_in_every_form_of_the_folder(home: Path, form: str) -> None:
    with pytest.raises(BlockAction, match=f"HEAD in {home}/on-main has not passed"):
        _push(_text(form, home, "on-main", "push origin HEAD"), home / "on-dev")


@pytest.mark.feature("git-guards-read-any-folder-form")
@pytest.mark.parametrize(("check", "call"), [(_commit, "commit -m x"), (_push, "push origin HEAD")])
@pytest.mark.parametrize("form", NAMED)
def test_a_folder_that_may_be_written_passes_in_every_form(home: Path, form: str, check: Check, call: str) -> None:
    check(_text(form, home, "on-dev", call), home / "on-main")


@pytest.mark.feature("git-guards-read-any-folder-form")
@pytest.mark.parametrize(("check", "call"), [(_commit, "commit"), (_push, "push")])
@pytest.mark.parametrize("form", UNREAD)
def test_a_folder_only_the_shell_knows_is_refused(home: Path, form: str, check: Check, call: str) -> None:
    with pytest.raises(BlockAction, match=f"git -C /absolute/path/to/worktree {call}"):
        check(_text(form, home, "on-dev", f"{call} origin"), home / "on-dev")


@pytest.mark.feature("git-guards-read-any-folder-form")
@pytest.mark.parametrize(("check", "call"), [(_commit, "commit -m x"), (_push, "push origin HEAD")])
@pytest.mark.parametrize("form", CURRENT)
def test_an_option_that_names_no_folder_leaves_the_current_one(home: Path, form: str, check: Check, call: str) -> None:
    command = _text(form, home, "on-dev", call)
    check(command, home / "on-dev")
    with pytest.raises(BlockAction, match="on 'main' branch|on-main has not passed"):
        check(command, home / "on-main")


@pytest.mark.feature("git-guards-read-any-folder-form")
@pytest.mark.parametrize("form", UNREAD)
def test_a_push_that_sends_no_commit_or_another_call_needs_no_folder(home: Path, form: str) -> None:
    for call in ("push --dry-run", "push origin --delete old", "status", "log --grep commit"):
        command = _text(form, home, "on-dev", call)
        _push(command, home / "on-dev")
        _commit(command, home / "on-dev")


@pytest.mark.feature("git-guards-read-any-folder-form")
@pytest.mark.parametrize("form", ["git -C {home}/missing {call}", "R={home}/missing; git -C $R {call}"])
def test_a_written_folder_that_is_missing_is_left_to_git(home: Path, form: str) -> None:
    _commit(_text(form, home, "on-main", "commit -m x"), home / "on-main")
    _push(_text(form, home, "on-main", "push"), home / "on-main")


@pytest.mark.feature("git-guards-read-any-folder-form")
def test_a_push_naming_the_git_folder_of_a_linked_worktree_is_graded_there(home: Path) -> None:
    _git(home / "on-main", "worktree", "add", "-q", "-b", "work", str(home / "linked"))
    guard = home / "linked" / "scripts" / "ci_prepush"
    guard.mkdir(parents=True)
    (guard / "__init__.py").write_text("")
    git_dir = _git(home / "linked", "rev-parse", "--absolute-git-dir")
    with pytest.raises(BlockAction, match=f"HEAD in {home}/linked has not passed"):
        _push(f"git --git-dir {git_dir} push origin HEAD", home / "on-dev")


@pytest.mark.feature("git-guards-read-any-folder-form")
def test_a_push_from_a_bare_repository_is_not_graded(home: Path) -> None:
    _git(home, "init", "-q", "--bare", "bare.git")
    _push(f"git --git-dir {home}/bare.git push origin HEAD", home / "on-main")


@pytest.mark.feature("git-guards-read-any-folder-form")
def test_a_git_folder_too_long_to_read_leaves_the_next_push_checked(home: Path) -> None:
    with pytest.raises(BlockAction, match=f"HEAD in {home}/on-main has not passed"):
        _push(f"git --git-dir {home}/{'a' * 256}/.git push; git push origin HEAD", home / "on-main")


@pytest.mark.feature("git-guards-read-any-folder-form")
@pytest.mark.parametrize("folder", ["$(pwd)", "`git rev-parse --show-toplevel`", "$(dirname $(pwd))"])
def test_a_push_to_main_is_refused_behind_a_folder_only_the_shell_knows(home: Path, folder: str) -> None:
    with pytest.raises(BlockAction, match="Pushing directly to main/master"):
        check_branch_guard(_payload(f"git -C {folder} push origin main", home / "on-dev"))


@pytest.mark.feature("git-guards-read-any-folder-form")
def test_the_live_check_fails_once_a_form_is_missed(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert branch_git_options.read_past_git_options() is True
    guards = {name: getattr(branch_guard, name) for name in ("check_branch_guard", "check_commit_on_main")}
    for missed in branch_git_options.ANY_FOLDER_FORM:
        for name, guard in guards.items():

            def missing(payload: dict[str, dict[str, str]], guard: Guard = guard, missed: str = missed) -> None:
                if payload["tool_input"]["command"] != missed:
                    guard(payload)

            monkeypatch.setattr(branch_guard, name, missing)
        assert branch_git_options.read_past_git_options() is False
