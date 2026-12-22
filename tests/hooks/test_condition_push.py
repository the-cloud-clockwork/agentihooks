"""A push that would land a condition file on a default branch needs the operator's words."""

import subprocess
from pathlib import Path

import pytest

from hooks.context import conditions

pytestmark = pytest.mark.unit

SID = "condition-push-proof"
CONDITION = "profiles/package/conditions/pre-bash-proof.sh"


def _git(root: Path, *args: str) -> None:
    identity = ("-c", "user.name=Proof", "-c", "user.email=proof@example.test")
    subprocess.run(["git", "-C", str(root), *identity, *args], check=True, capture_output=True)


def _write(root: Path, name: str) -> None:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("true\n")


@pytest.fixture
def worktree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    origin, tree = tmp_path / "origin.git", tmp_path / "tree"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "dev", str(origin)], check=True)
    subprocess.run(["git", "clone", "-q", str(origin), str(tree)], check=True, capture_output=True)
    _git(tree, "checkout", "-q", "-B", "dev")
    _git(tree, "commit", "-q", "--allow-empty", "-m", "seed")
    _git(tree, "push", "-q", "origin", "dev")
    _git(tree, "checkout", "-q", "-b", "feat")
    _write(tree, "notes.md")
    _git(tree, "add", "-A")
    _git(tree, "commit", "-q", "-m", "notes")
    monkeypatch.setattr(conditions, "_requested_on_task", lambda session_id: False)
    return tree


def _guard(tree: Path, command: str) -> str | None:
    return conditions.write_guard("Bash", {"command": command}, SID, str(tree))


@pytest.mark.feature("condition-push-needs-the-operators-words")
@pytest.mark.parametrize(
    "command",
    [
        "git push origin HEAD:dev",
        "git push origin feat:refs/heads/dev",
        "git push origin HEAD:$UNSET_BRANCH_FOR_THIS_PROOF",
        "python3 -m scripts.github_app_cli exec -- git push origin HEAD:dev",
    ],
)
def test_a_push_of_a_condition_file_to_dev_needs_the_operators_words(worktree: Path, command: str) -> None:
    _write(worktree, CONDITION)
    _git(worktree, "add", "-A")
    _git(worktree, "commit", "-q", "-m", "condition")

    assert _guard(worktree, command) == conditions.GATE_MESSAGE
    conditions.arm_gate(SID)
    assert _guard(worktree, command) is None


@pytest.mark.feature("condition-push-needs-the-operators-words")
def test_a_condition_file_committed_in_the_command_that_pushes_it_is_refused(worktree: Path) -> None:
    _write(worktree, CONDITION)

    assert _guard(worktree, "git add -A && git commit -m x && git push origin HEAD:dev") == conditions.GATE_MESSAGE


@pytest.mark.feature("condition-push-needs-the-operators-words")
def test_a_push_to_dev_whose_changes_cannot_be_read_is_refused(tmp_path: Path, worktree: Path) -> None:
    assert _guard(tmp_path, "git push origin HEAD:dev") == conditions.GATE_MESSAGE


@pytest.mark.feature("condition-push-needs-the-operators-words")
@pytest.mark.parametrize("command", ["git push origin HEAD:dev", "git commit -am x && git push origin HEAD:dev"])
def test_a_push_to_dev_with_no_condition_file_is_untouched(worktree: Path, command: str) -> None:
    assert _guard(worktree, command) is None


@pytest.mark.feature("condition-push-needs-the-operators-words")
def test_a_condition_file_still_reaches_its_own_branch(worktree: Path) -> None:
    _write(worktree, CONDITION)
    _git(worktree, "add", "-A")
    _git(worktree, "commit", "-q", "-m", "condition")

    assert _guard(worktree, "git push -u origin HEAD") is None
