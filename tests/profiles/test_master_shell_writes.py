import json
import subprocess
import sys
from pathlib import Path

import pytest

from hooks.context import master_coding
from profiles.package.roles._guards import no_code_edits

ROLES = Path(__file__).resolve().parents[2] / "profiles/package/roles"
GUARD = ROLES / "master/.claude/conditions/pre-bash-no_shell_writes.py"
FEATURE = "master-and-slave-refuse-shell-writes"
SID = "master-shell-proof"


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path / ".agentihooks"))
    monkeypatch.setenv("AGENTIHOOKS_SWARM", "proof-swarm")
    monkeypatch.setenv("AGENTIHOOKS_SWARM_TASK", "master")
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "tracked.txt").write_text("original\n")
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "add", "tracked.txt"], check=True)
    return tmp_path


def payload(home: Path, command: str) -> dict:
    return {
        "tool_name": "Bash",
        "tool_input": {"command": command},
        "cwd": str(home / "repo"),
        "session_id": SID,
    }


@pytest.mark.feature("master-and-slave-refuse-shell-writes")
@pytest.mark.parametrize("seat", ["master", "master-2"])
def test_the_master_profile_refuses_a_tracked_shell_write(
    home: Path, monkeypatch: pytest.MonkeyPatch, seat: str
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_SWARM_TASK", seat)
    result = subprocess.run(
        [sys.executable, str(GUARD)],
        input=json.dumps(payload(home, "printf changed > tracked.txt")),
        text=True,
        capture_output=True,
    )
    assert result.returncode == 2
    assert "master cannot write through the shell" in result.stderr
    assert "writes tracked.txt" in result.stderr
    assert "allow-master-coding" in result.stderr
    assert (home / "repo/tracked.txt").read_text() == "original\n"


@pytest.mark.feature("master-and-slave-refuse-shell-writes")
@pytest.mark.parametrize(
    "command",
    [
        "git diff && cat tracked.txt",
        "printf note >> ~/scratchpad/notes.md",
        "printf note >> untracked.txt",
        "printf note >> ../outside.txt",
        "mkdir -p ../new-folder",
        "git status --short",
        "cat >> ~/.agentihooks/swarm/proof-swarm/handoffs/handoff.md <<'EOF'\nnext\nEOF",
        "printf proof >> ~/.agentihooks/swarm/proof-swarm/tasks/master/proof.md",
        "agentihooks api --slug proof-swarm --as master join",
    ],
)
def test_master_orchestration_and_notes_stay_open(home: Path, command: str) -> None:
    assert no_code_edits.deny_reason(payload(home, command), "master", home) == ""


@pytest.mark.feature("master-and-slave-refuse-shell-writes")
@pytest.mark.parametrize("seat", ["master", "master-2"])
def test_only_the_typed_emergency_word_opens_the_shell_write(
    home: Path, monkeypatch: pytest.MonkeyPatch, seat: str
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_SWARM_TASK", seat)
    write = payload(home, "printf changed > tracked.txt")
    assert master_coding.observe(SID, "allow-master-coding", typed=False) == ""
    assert no_code_edits.deny_reason(write, "master", home)
    assert master_coding.observe(SID, "allow-master-coding", typed=True) == "open"
    assert no_code_edits.deny_reason(write, "master", home) == ""
    assert master_coding.observe(SID, "deny-master-coding", typed=True) == "closed"
    assert no_code_edits.deny_reason(write, "master", home)


@pytest.mark.feature("master-and-slave-refuse-shell-writes")
def test_the_coding_window_does_not_open_the_reviewer_shell(home: Path) -> None:
    master_coding.observe(SID, "allow-master-coding", typed=True)
    assert no_code_edits.deny_reason(payload(home, "echo changed > tracked.txt"), "reviewer", home)


@pytest.mark.feature("master-and-slave-refuse-shell-writes")
@pytest.mark.parametrize(
    "command",
    [
        "printf changed > tracked.txt",
        "printf changed | tee -a tracked.txt",
        "sed -i s/original/changed/ tracked.txt",
        "cp untracked.txt tracked.txt",
        "rm tracked.txt",
        "cd .. && printf changed > repo/tracked.txt",
        "bash -c 'printf changed > tracked.txt'",
        "eval 'printf changed > tracked.txt'",
    ],
)
def test_known_shell_writes_to_tracked_paths_are_refused(home: Path, command: str) -> None:
    assert "tracked repository path" in no_code_edits.deny_reason(payload(home, command), "master", home)
