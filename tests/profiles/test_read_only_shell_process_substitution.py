"""Read only seats judge a process substitution as part of the command it sits in, never as a command boundary."""

from pathlib import Path

import pytest

from hooks.context import read_only_shell
from profiles.package.roles._guards import no_code_edits

READ_ONLY = ("qa", "reviewer")
SWARM = {"AGENTIHOOKS_SWARM": "test-swarm", "AGENTIHOOKS_SWARM_TASK": "task1"}
TAIL = ". Reads, ~/scratchpad and the task folder stay open; send the change to its author."


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("HOME", str(tmp_path))
    for name, value in SWARM.items():
        monkeypatch.setenv(name, value)
    return tmp_path


def _verdicts(home: Path, role: str, command: str) -> tuple[str, str]:
    payload = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(home / "repo")}
    found = read_only_shell.write_reason(command, home / "repo", [(home / "scratchpad").resolve()])
    return found, no_code_edits.deny_reason(payload, role, home)


def _refused(role: str, found: str) -> tuple[str, str]:
    return found, f"{role} cannot write through the shell: the command {found}{TAIL}"


@pytest.mark.feature("read-only-seats-refuse-ref-writes-after-process-substitution")
@pytest.mark.parametrize("role", READ_ONLY)
@pytest.mark.parametrize(
    ("command", "found"),
    [
        ("git tag <(true) -d v1", "runs git tag"),
        ("git tag >(cat) -d v1", "runs git tag"),
        ("git tag ><(cat) -d v1", "runs git tag"),
        ("git tag -l v<(true) -d v1", "runs git tag"),
        ("git branch <(true) -D main", "runs git branch"),
        ("git branch >(cat) --delete --force feature", "runs git branch"),
        ("git log > >(cat)x", "writes >(cat)x"),
    ],
)
def test_a_read_only_seat_refuses_writes_placed_after_a_process_substitution(
    home: Path, role: str, command: str, found: str
) -> None:
    assert _verdicts(home, role, command) == _refused(role, found)


@pytest.mark.feature("read-only-seats-refuse-ref-writes-after-process-substitution")
@pytest.mark.parametrize("role", READ_ONLY)
@pytest.mark.parametrize(
    ("command", "found"),
    [
        ("cat <(git branch -D main)", "runs git branch"),
        ("diff <(git tag -d v1) x", "runs git tag"),
        ("echo v<(git tag -d v1)", "runs git tag"),
        ("git log > >(git tag -d v1)", "runs git tag"),
        ("bash <(echo git tag -d v1)", "feeds a script to bash on its input"),
        ("cd ~/scratchpad; cd <(true); touch ../app.py", "writes ../app.py"),
    ],
)
def test_a_read_only_seat_still_judges_what_a_process_substitution_runs(
    home: Path, role: str, command: str, found: str
) -> None:
    assert _verdicts(home, role, command) == _refused(role, found)


@pytest.mark.feature("read-only-seats-refuse-ref-writes-after-process-substitution")
@pytest.mark.parametrize("role", READ_ONLY)
@pytest.mark.parametrize(
    "command",
    [
        "diff <(git tag -l) <(git tag --list 'v*')",
        "comm -3 <(git branch -r) <(git branch -a);",
        "git log --oneline | tee >(wc -l)",
        "git tag -l > >(wc -l)",
        'while read -r tag; do echo "$tag"; done < <(git tag -l)',
        'echo "<(rm app.py)"',
        "cat <<EOF\n<(rm app.py)\nEOF",
    ],
)
def test_a_read_only_seat_keeps_reads_through_process_substitutions(home: Path, role: str, command: str) -> None:
    assert _verdicts(home, role, command) == ("", "")


@pytest.mark.feature("read-only-seats-refuse-ref-writes-after-process-substitution")
@pytest.mark.parametrize("role", READ_ONLY)
@pytest.mark.parametrize(
    "command",
    [
        "source <(echo git tag -d v1)",
        "source -- <(echo git tag -d v1)",
        ". <(echo git branch -D main)",
        "builtin source <(echo git tag -d v1)",
    ],
)
def test_a_read_only_seat_refuses_sourcing_a_process_substitution(home: Path, role: str, command: str) -> None:
    assert _verdicts(home, role, command) == _refused(role, "sources the output of a process substitution")


@pytest.mark.feature("read-only-seats-refuse-ref-writes-after-process-substitution")
@pytest.mark.parametrize("role", READ_ONLY)
@pytest.mark.parametrize("command", ["source", "source ~/scratchpad/notes.sh", ". ~/scratchpad/notes.sh"])
def test_a_read_only_seat_keeps_sourcing_a_plain_script(home: Path, role: str, command: str) -> None:
    assert _verdicts(home, role, command) == ("", "")
