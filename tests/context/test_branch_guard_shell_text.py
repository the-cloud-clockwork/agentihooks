import subprocess
from pathlib import Path

import pytest

from hooks.context import _strip
from hooks.context.branch_guard import check_branch_guard, check_commit_on_main
from hooks.hook_manager import BlockAction
from scripts.feature_checks import shell_text_git_commands
from scripts.swarm import fresh_proof

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("outside_a_guarded_repository")]

SESSION = "shell-text"
PIPED = (
    "echo '{git}' | bash",
    'printf "{git}\\n" | sudo sh -s',
    "echo '{git}' | tee log | bash",
    "echo '{git}' | {{ read first; bash; }}",
    "cat <<'E' | bash\n{git}\nE",
    "cat <<< '{git}' | bash",
    "TEXT='{git}'; echo \"$TEXT\" | bash",
)
HANDED = (
    "bash -c '{git}'",
    "eval '{git}'",
    "eval \"$(printf '{git}')\"",
    "bash <<< '{git}'",
    "bash <<'E'\n{git}\nE",
    "bash < <(echo '{git}')",
    "bash -c \"echo '{git}' | sh\"",
)
JUDGED = (
    ("git tag v1.2.3", "Git tagging"),
    ("git push origin main", "Pushing directly to main/master"),
    ("git push --force origin dev", "Force push is blocked"),
    ("git config push.followTags true", "Pushing tags"),
    ("git switch -c topic", "agent branch creation is disabled"),
)
DATA = (
    "git commit -m 'say why {git} is refused'",
    "grep -rn '{git}' docs | head",
    "echo '{git}'",
    "echo '{git}' > notes.md; bash build.sh",
    "echo '{git}' | bash build.sh",
    "echo '{git}' | bash -c 'cat'",
    "sh notify.sh '{git} went through'",
    "git commit -m 'after {git}' && echo 'ls' | bash",
    "cat <<'E' && bash build.sh\n{git}\nE",
    "git commit -F - <<'E'\necho '{git}' | bash\nE",
    "echo 'echo \"{git}\"' | bash",
)


@pytest.fixture(autouse=True)
def _disable_bypass_lookup(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENTIHOOKS_DISABLE_BYPASS_LOOKUP", "1")


@pytest.fixture
def home(tmp_path: Path) -> Path:
    for branch in ("main", "dev"):
        folder = tmp_path / f"on-{branch}"
        subprocess.run(["git", "init", "-q", "-b", branch, str(folder)], check=True)
        identity = ["-c", "user.name=x", "-c", "user.email=x@example.com"]
        subprocess.run(["git", *identity, "commit", "-q", "--allow-empty", "-m", "x"], cwd=folder, check=True)
    return tmp_path


def _check(command: str) -> None:
    check_branch_guard({"tool_input": {"command": command}, "session_id": SESSION})


def _commit(command: str, cwd: Path) -> None:
    check_commit_on_main({"tool_input": {"command": command}, "cwd": str(cwd), "session_id": SESSION})


@pytest.mark.feature("branch-guard-text-a-shell-runs")
@pytest.mark.parametrize("form", PIPED)
@pytest.mark.parametrize(("git", "refusal"), JUDGED)
def test_text_piped_into_a_shell_is_refused(form: str, git: str, refusal: str) -> None:
    with pytest.raises(BlockAction, match=refusal):
        _check(form.format(git=git))


@pytest.mark.feature("branch-guard-text-a-shell-runs")
@pytest.mark.parametrize("form", HANDED)
@pytest.mark.parametrize(("git", "refusal"), JUDGED)
def test_text_handed_to_a_shell_is_refused(form: str, git: str, refusal: str) -> None:
    with pytest.raises(BlockAction, match=refusal):
        _check(form.format(git=git))


@pytest.mark.feature("branch-guard-text-a-shell-runs")
@pytest.mark.parametrize("form", DATA)
@pytest.mark.parametrize("git", [git for git, _ in JUDGED])
def test_text_that_is_only_data_passes(form: str, git: str) -> None:
    _check(form.format(git=git))


@pytest.mark.feature("branch-guard-text-a-shell-runs")
@pytest.mark.parametrize("form", (*PIPED, *HANDED))
@pytest.mark.parametrize("git", ["cd {home}/on-main && git commit -m x", "git -C {home}/on-main commit -m x"])
def test_a_commit_in_shell_text_is_judged_in_the_folder_it_names(home: Path, form: str, git: str) -> None:
    with pytest.raises(BlockAction, match="git commit on 'main'"):
        _commit(form.format(git=git.format(home=home)), home / "on-dev")


@pytest.mark.feature("branch-guard-text-a-shell-runs")
@pytest.mark.parametrize("form", (*PIPED, *HANDED))
def test_a_commit_in_shell_text_passes_on_another_branch(home: Path, form: str) -> None:
    _commit(form.format(git=f"cd {home}/on-dev && git commit -m x"), home / "on-dev")


@pytest.mark.feature("branch-guard-text-a-shell-runs")
@pytest.mark.parametrize("form", DATA)
def test_a_commit_named_in_data_is_not_judged_in_the_folder_it_names(home: Path, form: str) -> None:
    _commit(form.format(git=f"cd {home}/on-main && git commit -m x"), home / "on-dev")


@pytest.mark.feature("branch-guard-text-a-shell-runs")
def test_a_text_that_prints_itself_without_end_is_judged_and_left() -> None:
    _check('A=\'A=%s; printf "$A" "$A" | bash\'; printf "$A" "$A" | bash')


@pytest.mark.feature("branch-guard-text-a-shell-runs")
def test_the_registered_check_passes_on_the_guard() -> None:
    assert fresh_proof.CHECKS["shell-text-git-commands"] is shell_text_git_commands.judged_as_a_command
    assert shell_text_git_commands.judged_as_a_command() is True


@pytest.mark.feature("branch-guard-text-a-shell-runs")
def test_the_check_fails_once_no_shell_text_is_read(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_strip, "shell_texts", lambda command: [])
    assert shell_text_git_commands.judged_as_a_command() is False


@pytest.mark.feature("branch-guard-text-a-shell-runs")
def test_the_check_fails_once_data_is_read_as_shell_text(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_strip, "shell_texts", lambda command: command.split("'")[1:2])
    assert shell_text_git_commands.judged_as_a_command() is False
