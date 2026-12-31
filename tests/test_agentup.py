"""``agentup`` of the managed shell block, run in bash against an ``agentihooks`` that prints what it was given."""

import os
import subprocess
from pathlib import Path

import pytest

from scripts import install

OLDER = 'export KEEP=1\nagentup() { echo "older $*"; }\n'
CLAUDE = ["claude", "--route", "claude-ai", "--slot"]
CODEX = ["codex", "--slot"]
THREAD = "0198c0de-0000-7000-8000-000000000001"


@pytest.fixture
def bashrc(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / ".bashrc"
    path.write_text(OLDER)
    monkeypatch.setattr(install, "_BASHRC", path)
    monkeypatch.setattr(install, "_ENV_FILE_DST", tmp_path / "state" / ".env")
    install._update_bashrc_block()
    stub = tmp_path / "bin" / "agentihooks"
    stub.parent.mkdir()
    stub.write_text("#!/usr/bin/env bash\nprintf '%s\\n' \"$@\"\nexit 7\n")
    stub.chmod(0o755)
    return path


def _agentup(bashrc: Path, *args: str) -> tuple[int, list[str]]:
    script = f'set -u; . "{bashrc}" 2>/dev/null; agentup "$@"'
    done = subprocess.run(
        ["bash", "--noprofile", "--norc", "-c", script, "bash", *args],
        env={"HOME": str(bashrc.parent), "PATH": f"{bashrc.parent / 'bin'}:{os.environ['PATH']}"},
        capture_output=True,
        text=True,
    )
    return done.returncode, done.stdout.splitlines()


@pytest.mark.parametrize(
    ("typed", "given"),
    [
        ([], [*CLAUDE, "1"]),
        (["-r"], [*CLAUDE, "1", "-r"]),
        (["--slot", "3", "-r", "id 1"], [*CLAUDE, "3", "-r", "id 1"]),
        (["--effort", "high", "--slot=2", "fix the bug"], [*CLAUDE, "2", "--effort", "high", "fix the bug"]),
        (["--resume=x", "-p", "a", ""], [*CLAUDE, "1", "--resume=x", "-p", "a", ""]),
        (["--slot"], [*CLAUDE, ""]),
        (["--", "--codex", "--slot", "2"], [*CLAUDE, "1", "--", "--codex", "--slot", "2"]),
    ],
)
@pytest.mark.feature("agentup-codex-slot")
def test_without_the_flag_claude_starts_as_before(bashrc: Path, typed: list[str], given: list[str]) -> None:
    assert _agentup(bashrc, *typed) == (7, given)


@pytest.mark.parametrize(
    ("typed", "given"),
    [
        (["--codex"], [*CODEX, "1"]),
        (["--codex", "--slot", "2"], [*CODEX, "2"]),
        (["--slot=2", "--codex"], [*CODEX, "2"]),
        (["--codex", "--slot"], [*CODEX, ""]),
        (["--codex", "--slot", "2", "-r"], [*CODEX, "2", "resume"]),
        (["-r", THREAD, "--codex"], [*CODEX, "1", "resume", THREAD]),
        (["-r", "--codex", THREAD], [*CODEX, "1", "resume", THREAD]),
        (["--codex", "--resume"], [*CODEX, "1", "resume"]),
        (["--codex", f"--resume={THREAD}"], [*CODEX, "1", "resume", THREAD]),
        (["-m", "gpt 5", "--codex", "fix the bug"], [*CODEX, "1", "-m", "gpt 5", "fix the bug"]),
        (["--codex", "--", "-r", "--slot"], [*CODEX, "1", "--", "-r", "--slot"]),
    ],
)
@pytest.mark.feature("agentup-codex-slot")
def test_the_flag_starts_codex_wherever_it_stands(bashrc: Path, typed: list[str], given: list[str]) -> None:
    assert _agentup(bashrc, *typed) == (7, given)


@pytest.mark.parametrize("typed", [["--help"], ["--codex", "--help"]])
@pytest.mark.feature("agentup-codex-slot")
def test_help_names_both_and_starts_nothing(bashrc: Path, typed: list[str]) -> None:
    code, said = _agentup(bashrc, *typed)
    text = "\n".join(said)
    assert code == 0
    assert "Claude Code" in text and "--codex" in text and "--slot" in text


@pytest.mark.feature("agentup-codex-slot")
def test_installing_twice_leaves_one_function_and_every_older_line(bashrc: Path) -> None:
    once = bashrc.read_text()
    install._update_bashrc_block()
    assert bashrc.read_text() == once
    assert once.startswith(OLDER)
    assert once.count("agentup() {") == 2
    assert install._remove_bashrc_block()
    assert bashrc.read_text() == OLDER
