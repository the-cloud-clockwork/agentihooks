"""Read only seats list the tags that contain a commit and never write a tag or pass a substituted tag operand."""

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


@pytest.mark.feature("read-only-seats-query-tag-containment")
@pytest.mark.parametrize("role", READ_ONLY)
@pytest.mark.parametrize(
    "command",
    [
        "git tag --contains 2d43ebd09",
        "git tag --contains=2d43ebd09",
        "git tag --contains",
        "git tag -l --contains HEAD 'v*'",
        "git tag --list",
        "git tag --list 'v1.*'",
    ],
)
def test_a_read_only_seat_lists_tags_and_the_tags_containing_a_commit(home: Path, role: str, command: str) -> None:
    assert _verdicts(home, role, command) == ("", "")


@pytest.mark.feature("read-only-seats-query-tag-containment")
@pytest.mark.parametrize("role", READ_ONLY)
@pytest.mark.parametrize(
    "command",
    [
        "git tag v9.9.9",
        "git tag v9.9.9 2d43ebd09",
        "git tag -d v1",
        "git tag -a v9.9.9 -m release",
        "git tag -l -d v1",
        "git tag --contains HEAD -f v1",
        "git tag --contains $(git rev-parse HEAD)",
        "git tag --contains=$(git rev-parse HEAD)",
        "git tag --contains `git rev-parse HEAD`",
        'git tag -l "$PATTERN"',
        "git tag --contains HEAD {-d,}v1",
        "git tag --list {-d,}v1",
        "git tag -- --contains",
    ],
)
def test_a_read_only_seat_refuses_tag_writes_and_substituted_operands(home: Path, role: str, command: str) -> None:
    refused = f"{role} cannot write through the shell: the command runs git tag{TAIL}"

    assert _verdicts(home, role, command) == ("runs git tag", refused)
