import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from profiles.package.roles._guards import no_code_edits

SOURCE = Path(no_code_edits.__file__).resolve().parents[4]
GUARD = SOURCE / "profiles/package/roles/master/.claude/conditions/pre-bash-no_shell_writes.py"
RUN = """
import runpy
import sys
from hooks.context import master_coding
master_coding.record_seat("master-shell-check", "shell-check", "master")
master_coding.observe("master-shell-check", sys.argv[2], typed=True)
runpy.run_path(sys.argv[1], run_name="__main__")
"""


def _judge(home: Path, seat: str, command: str, word: str = "") -> subprocess.CompletedProcess[str]:
    payload = {
        "tool_name": "Bash",
        "tool_input": {"command": command},
        "cwd": str(home / "repo"),
        "session_id": "master-shell-check",
    }
    env = {
        "PATH": os.environ.get("PATH", os.defpath),
        "HOME": str(home),
        "AGENTIHOOKS_HOME": str(home / ".agentihooks"),
        "AGENTIHOOKS_SWARM": "shell-check",
        "AGENTIHOOKS_SWARM_TASK": seat,
        "PYTHONPATH": str(SOURCE),
    }
    if not seat:
        env.pop("AGENTIHOOKS_SWARM")
    return subprocess.run(
        [sys.executable, "-c", RUN, str(GUARD), word],
        cwd=SOURCE,
        env=env,
        input=json.dumps(payload),
        text=True,
        capture_output=True,
        timeout=15,
        check=False,
    )


def _cases(home: Path, seat: str) -> bool:
    write = "printf changed > tracked.txt"
    refused = _judge(home, seat, write)
    if refused.returncode != 2 or not all(
        text in refused.stderr for text in ("writes tracked.txt", "tracked repository path", "allow-master-coding")
    ):
        return False
    for prefix in ("ls > /dev/null; ", "echo note > /nope/x; "):
        if _judge(home, seat, prefix + write).returncode != 2:
            return False
    commands = (
        "cat tracked.txt && git diff",
        "printf note >> ~/scratchpad/notes.md",
        "printf note >> ~/.agentihooks/swarm/shell-check/handoffs/handoff.md",
        "printf note >> untracked.txt",
        "printf note >> ../outside.txt",
    )
    if any(_judge(home, seat, command).returncode for command in commands):
        return False
    opened = _judge(home, seat, write, "allow-master-coding")
    closed = _judge(home, seat, write, "deny-master-coding")
    return opened.returncode == 0 and closed.returncode == 2


def holds() -> bool:
    if not GUARD.is_file():
        return False
    scratchpad = Path.home() / "scratchpad"
    scratchpad.mkdir(exist_ok=True)
    with TemporaryDirectory(prefix="master-shell-check-", dir=scratchpad) as folder:
        home = Path(folder)
        repo = home / "repo"
        repo.mkdir()
        tracked = repo / "tracked.txt"
        tracked.write_text("original\n")
        subprocess.run(["git", "init", "-q", str(repo)], check=True, capture_output=True, timeout=15)
        subprocess.run(["git", "-C", str(repo), "add", "tracked.txt"], check=True, capture_output=True, timeout=15)
        return (
            all(_cases(home, seat) for seat in ("master", "master-2", "slave", "slave-2", ""))
            and tracked.read_text() == "original\n"
        )


if __name__ == "__main__":
    raise SystemExit(0 if holds() else 1)
