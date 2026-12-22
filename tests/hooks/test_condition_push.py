"""A push that brings a condition file to a default branch needs the operator's words, and no other push is held."""

import subprocess
from pathlib import Path
from typing import Any

import pytest

from hooks.context import condition_push, conditions

pytestmark = pytest.mark.unit

SID = "condition-push-proof"
CONDITION = "profiles/package/conditions/pre-bash-proof.sh"
TO_DEV = "git push origin HEAD:dev"


def _git(root: Path, *args: str) -> None:
    identity = ("-c", "user.name=Proof", "-c", "user.email=proof@example.test")
    subprocess.run(["git", "-C", str(root), *identity, *args], check=True, capture_output=True)


def _commit(root: Path, name: str, text: str = "true\n") -> None:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", name)


def _checkout(folder: Path, seed: str) -> Path:
    """A clone on a feature branch one commit past the dev it pushed, which holds the seed file."""
    origin, tree = folder / "origin.git", folder / "tree"
    folder.mkdir()
    subprocess.run(["git", "init", "-q", "--bare", "-b", "dev", str(origin)], check=True)
    subprocess.run(["git", "clone", "-q", str(origin), str(tree)], check=True, capture_output=True)
    _git(tree, "symbolic-ref", "HEAD", "refs/heads/dev")
    _commit(tree, seed)
    _git(tree, "push", "-q", "origin", "dev")
    _git(tree, "checkout", "-q", "-b", "feat")
    _commit(tree, "notes.md")
    return tree


@pytest.fixture
def tree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(conditions, "_requested_on_task", lambda session_id: False)
    return _checkout(tmp_path / "held", "profiles/package/conditions/pre-any-seed.sh")


@pytest.fixture
def plain(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(conditions, "_requested_on_task", lambda session_id: False)
    return _checkout(tmp_path / "plain", "src/conditions/rule.py")


def _guard(cwd: Path, command: str) -> str | None:
    return conditions.write_guard("Bash", {"command": command}, SID, str(cwd))


def _silence_git(monkeypatch: pytest.MonkeyPatch) -> None:
    def silent(command: list[str], **options: Any) -> None:
        raise subprocess.TimeoutExpired(command, options["timeout"])

    monkeypatch.setattr(condition_push.subprocess, "run", silent)


@pytest.mark.feature("condition-push-needs-the-operators-words")
def test_a_push_to_dev_without_a_condition_file_passes_from_every_folder(tmp_path: Path, tree: Path) -> None:
    second = tmp_path / "second"
    _git(tree, "worktree", "add", "-q", "-b", "other", str(second))
    _commit(second, "other.md")

    assert _guard(tree, TO_DEV) is None
    assert _guard(second, TO_DEV) is None
    assert _guard(tmp_path, f"git -C {tree} push origin HEAD:dev") is None
    assert _guard(tmp_path, f"cd {second} && {TO_DEV}") is None
    assert _guard(tree, f"git commit -am x && {TO_DEV}") is None


@pytest.mark.feature("condition-push-needs-the-operators-words")
def test_a_repository_with_no_conditions_folder_is_never_refused(plain: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _commit(plain, "src/conditions/more.py")
    assert _guard(plain, TO_DEV) is None
    _git(plain, "update-ref", "-d", "refs/remotes/origin/dev")
    assert _guard(plain, TO_DEV) is None
    _silence_git(monkeypatch)
    assert _guard(plain, TO_DEV) is None


@pytest.mark.feature("condition-push-needs-the-operators-words")
def test_a_missing_origin_ref_names_the_fetch_and_the_same_push_passes_after_it(tree: Path) -> None:
    _git(tree, "update-ref", "-d", "refs/remotes/origin/dev")
    assert "Run git fetch origin as its own command" in str(_guard(tree, TO_DEV))
    assert _guard(tree, "git push origin main") is None
    _git(tree, "fetch", "-q", "origin")
    assert _guard(tree, TO_DEV) is None


@pytest.mark.feature("condition-push-needs-the-operators-words")
def test_a_stale_origin_ref_names_the_fetch_and_the_same_push_passes_after_it(tmp_path: Path, tree: Path) -> None:
    ahead, origin = tmp_path / "ahead", tree.parent / "origin.git"
    subprocess.run(["git", "clone", "-q", str(origin), str(ahead)], check=True, capture_output=True)
    _commit(ahead, CONDITION)
    _git(ahead, "push", "-q", "origin", "dev")
    _git(tree, "remote", "set-url", "origin", f"file://{origin}")
    _git(tree, "fetch", "-q", str(origin), "dev")
    _git(tree, "rebase", "-q", "FETCH_HEAD")

    assert "run git fetch origin and push again" in str(_guard(tree, TO_DEV))
    _git(tree, "fetch", "-q", "origin")
    assert _guard(tree, TO_DEV) is None


@pytest.mark.feature("condition-push-needs-the-operators-words")
def test_a_git_that_does_not_answer_names_the_fetch_and_the_push_passes_once_it_does(
    tree: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with monkeypatch.context() as slow:
        _silence_git(slow)
        assert "Run git fetch origin as its own command" in str(_guard(tree, TO_DEV))
    assert _guard(tree, TO_DEV) is None


@pytest.mark.feature("condition-push-needs-the-operators-words")
@pytest.mark.parametrize(
    "command",
    [
        "git push",
        "git push -u origin HEAD",
        "git push origin feat",
        "git push origin HEAD:refs/heads/feat",
        "git push origin v1.2.3",
        "git push origin refs/tags/dev",
        "git push --tags",
    ],
)
def test_a_push_of_a_feature_branch_or_a_tag_is_not_read(
    tree: Path, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    def read(*args: object) -> None:
        raise AssertionError("the gate read a push that writes no default branch")

    _commit(tree, CONDITION)
    monkeypatch.setattr(condition_push, "_changed", read)
    assert _guard(tree, command) is None


@pytest.mark.feature("condition-push-needs-the-operators-words")
@pytest.mark.parametrize(
    "command",
    [
        TO_DEV,
        "git push origin feat:refs/heads/dev",
        "git push origin HEAD:$UNSET_BRANCH_FOR_THIS_PROOF",
        f"python3 -m scripts.github_app_cli exec -- {TO_DEV}",
    ],
)
def test_a_push_that_brings_a_condition_file_to_dev_needs_the_operators_words(tree: Path, command: str) -> None:
    _commit(tree, CONDITION)

    refused = str(_guard(tree, command))
    assert refused.startswith(conditions.GATE_MESSAGE) and CONDITION in refused
    conditions.arm_gate(SID)
    assert _guard(tree, command) is None


@pytest.mark.feature("condition-push-needs-the-operators-words")
def test_a_condition_file_committed_by_the_command_that_pushes_is_sent_to_its_own_push(tree: Path) -> None:
    (tree / CONDITION).write_text("true\n")

    assert "Run the git push as its own command" in str(_guard(tree, f"git add -A && git commit -m x && {TO_DEV}"))
