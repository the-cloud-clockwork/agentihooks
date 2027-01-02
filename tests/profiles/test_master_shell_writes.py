import json
import subprocess
import sys
from pathlib import Path

import pytest

from hooks.context import master_coding, refusal_trace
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
        'printf "%s" "$(printf changed > tracked.txt)"',
    ],
)
def test_known_shell_writes_to_tracked_paths_are_refused(home: Path, command: str) -> None:
    assert "tracked repository path" in no_code_edits.deny_reason(payload(home, command), "master", home)


@pytest.mark.feature("master-and-slave-refuse-shell-writes")
@pytest.mark.parametrize("source", ["tracked.txt", "untracked.txt"])
def test_directory_copies_judge_the_affected_filename(home: Path, source: str) -> None:
    destination = home / "repo/existing"
    destination.mkdir()
    (destination / "tracked.txt").write_text("original\n")
    subprocess.run(["git", "-C", str(home / "repo"), "add", "existing/tracked.txt"], check=True)
    reason = no_code_edits.deny_reason(payload(home, f"cp ../{source} existing/"), "master", home)
    assert bool(reason) == (source == "tracked.txt")
    if source == "tracked.txt":
        assert no_code_edits.deny_reason(payload(home, "cp ../tracked.txt ."), "master", home)


@pytest.mark.feature("master-and-slave-refuse-shell-writes")
def test_a_literal_assignment_cannot_hide_a_tracked_destination(home: Path) -> None:
    reason = no_code_edits.deny_reason(payload(home, 'target=tracked.txt; printf changed > "$target"'), "master", home)
    assert "tracked repository path" in reason


@pytest.mark.feature("master-and-slave-refuse-shell-writes")
def test_master_subagents_keep_the_edit_tools_worktree_permission(home: Path) -> None:
    repo = home / "dev/worktrees/proof/child"
    repo.mkdir(parents=True)
    (repo / "tracked.txt").write_text("original\n")
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "add", "tracked.txt"], check=True)
    write = payload(home, f"printf changed > {repo}/tracked.txt")
    write["agent_id"] = "child"
    assert no_code_edits.deny_reason(write, "master", home) == ""
    write["tool_input"] = {"command": "printf changed > tracked.txt"}
    assert no_code_edits.deny_reason(write, "master", home)


@pytest.mark.feature("master-and-slave-refuse-shell-writes")
def test_tracked_notes_inside_the_edit_tools_open_folders_stay_open(home: Path) -> None:
    scratch = home / "scratchpad"
    scratch.mkdir()
    (scratch / "notes.md").write_text("note\n")
    subprocess.run(["git", "init", "-q", str(scratch)], check=True)
    subprocess.run(["git", "-C", str(scratch), "add", "notes.md"], check=True)
    assert no_code_edits.deny_reason(payload(home, "printf note >> ~/scratchpad/notes.md"), "master", home) == ""


@pytest.mark.feature("master-and-slave-refuse-shell-writes")
@pytest.mark.parametrize("error", [OSError("git unavailable"), subprocess.TimeoutExpired("git", 2)])
def test_git_errors_leave_reads_and_writes_open(home: Path, monkeypatch: pytest.MonkeyPatch, error: Exception) -> None:
    def failed(path: Path) -> bool:
        raise error

    logged: list[str] = []
    monkeypatch.setattr(refusal_trace, "allowed", lambda payload, reason: logged.append(reason))
    monkeypatch.setattr(no_code_edits, "_tracked", failed)
    assert no_code_edits.deny_reason(payload(home, "cat tracked.txt"), "master", home) == ""
    assert logged == []
    assert no_code_edits.deny_reason(payload(home, "printf changed > tracked.txt"), "master", home) == ""
    assert logged == [f"master shell decision failed open: {type(error).__name__}"]


@pytest.mark.feature("master-and-slave-refuse-shell-writes")
def test_making_an_existing_folder_does_not_count_as_writing_its_tracked_files(home: Path) -> None:
    assert no_code_edits.deny_reason(payload(home, "mkdir -p ."), "master", home) == ""


@pytest.mark.feature("master-and-slave-refuse-shell-writes")
@pytest.mark.parametrize("seat", ["slave", "slave-2", ""])
def test_the_master_profile_holds_for_slave_and_standalone_sessions(
    home: Path, monkeypatch: pytest.MonkeyPatch, seat: str
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_SWARM_TASK", seat)
    if not seat:
        monkeypatch.delenv("AGENTIHOOKS_SWARM")
    master_coding.record_seat(SID, "proof-swarm", seat or "master")
    write = payload(home, "printf changed > tracked.txt")
    assert no_code_edits.deny_reason(write, "master", home)
    assert master_coding.observe(SID, "allow-master-coding", typed=True) == "open"
    assert no_code_edits.deny_reason(write, "master", home) == ""


@pytest.mark.feature("master-and-slave-refuse-shell-writes")
def test_git_failure_is_logged_outside_the_parent_hook_process(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm import hook_process

    def failed(path: Path) -> bool:
        raise OSError("git unavailable")

    monkeypatch.setattr(hook_process, "active", False)
    monkeypatch.setattr(refusal_trace, "folder", lambda: home / "refusals")
    monkeypatch.setattr(no_code_edits, "_tracked", failed)
    assert no_code_edits.deny_reason(payload(home, "printf changed > tracked.txt"), "master", home) == ""
    record = json.loads((home / "refusals" / f"{SID}.jsonl").read_text())
    assert record["step"] == "allowed"
    assert record["text"] == "master shell decision failed open: OSError"


@pytest.mark.feature("master-and-slave-refuse-shell-writes")
@pytest.mark.parametrize(
    "command",
    [
        "printf x > tracked.txt",
        "echo a > /tmp/a-note; sed -i s/one/two/ tracked.txt",
        "sed -i s/one/two/ tracked.txt 2>/dev/null",
        "sed -i s/one/two/ tracked.txt > /dev/null 2>&1",
        "echo a > ~/note.txt && sed -i s/one/two/ tracked.txt",
        "echo a > /nope/x; sed -i s/one/two/ tracked.txt",
        "echo a > $SOMEWHERE; sed -i s/one/two/ tracked.txt",
        "echo x | tee tracked.txt",
        "cd src && sed -i s/one/two/ a.py",
        "printf x > {home}/repo/tracked.txt",
        "printf x > {home}/scratchpad/link",
        "rm tracked.txt",
        "rm -r src",
        "mv tracked.txt ../gone.txt",
        "cp /etc/hostname tracked.txt",
        "ls\nsed -i s/one/two/ tracked.txt",
        "F=tracked.txt; echo y | tee $F",
    ],
)
def test_front_door_tracked_write_cases(home: Path, command: str) -> None:
    source = home / "repo/src"
    source.mkdir()
    (source / "a.py").write_text("one\n")
    subprocess.run(["git", "-C", str(home / "repo"), "add", "src/a.py"], check=True)
    scratch = home / "scratchpad"
    scratch.mkdir()
    (scratch / "link").symlink_to(home / "repo/tracked.txt")
    assert no_code_edits.deny_reason(payload(home, command.format(home=home)), "master", home)


@pytest.mark.feature("master-and-slave-refuse-shell-writes")
@pytest.mark.parametrize(
    "command",
    [
        "cat tracked.txt && git diff",
        "echo a > ~/scratchpad/n.md",
        "ls > /dev/null 2>&1",
        "echo a > /tmp/a-note",
        "mkdir -p src",
        "echo a > new.txt",
        "echo a > tracked.txt 'broken quote",
    ],
)
def test_front_door_open_shell_cases(home: Path, command: str) -> None:
    source = home / "repo/src"
    source.mkdir()
    (source / "a.py").write_text("one\n")
    subprocess.run(["git", "-C", str(home / "repo"), "add", "src/a.py"], check=True)
    assert no_code_edits.deny_reason(payload(home, command), "master", home) == ""


@pytest.mark.feature("master-and-slave-refuse-shell-writes")
@pytest.mark.parametrize("error", [OSError("git unavailable"), subprocess.TimeoutExpired("git", 2)])
def test_a_failed_target_does_not_skip_the_next_target(
    home: Path, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    def judged(path: Path) -> bool:
        if path.name == "outside.txt":
            raise error
        return path.name == "tracked.txt"

    monkeypatch.setattr(no_code_edits, "_tracked", judged)
    reason = no_code_edits.deny_reason(payload(home, "echo a > ../outside.txt; echo b > tracked.txt"), "master", home)
    assert "tracked repository path" in reason
