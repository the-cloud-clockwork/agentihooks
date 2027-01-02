"""Live check that the seat words smoke leaves no seeded login behind, asked of the installed code with a made up login
and a stand in terminal server. No session starts and no login slot is opened."""

import contextlib
import io
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

ENDINGS = {"red": 0, "stopped": 143, "killed": -9}
HERDR = """#!/usr/bin/env bash
if [[ $1 == server ]]; then echo "stand in server"; touch "$0.$$"; exec sleep 20; fi
echo '{"result": {"root_pane": {"pane_id": "w1:p1"}}}'
"""
PLAYED = """
import json, os, signal, sys, threading
from pathlib import Path
from scripts import master_claude_login as login
from scripts.swarm import seat_words_smoke as smoke

how, home = sys.argv[1], Path(os.environ["HOME"])
both = threading.Barrier(len(smoke.KINDS), timeout=60)

def run(play):
    folder = play.master.rig.folder
    first = both.wait() == 0
    if how == "red":
        raise smoke.Red("probe")
    if first:
        ending = {"stopped": signal.SIGTERM, "killed": signal.SIGKILL}[how]
        signal.pidfd_send_signal(os.pidfd_open(os.getpid()), ending)
    try:
        smoke.wait("the removal", 10, lambda: not folder.exists(), every=0.1)
    except smoke.Red:
        (home / "late").touch()
        raise

smoke.Play.run = run
signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
print(json.dumps(smoke.played(smoke.KINDS, {login.GRANT: {"accessToken": "made up"}, login.ACCOUNT: {}})))
"""


def ended(home: Path, how: str) -> "subprocess.CompletedProcess[str]":
    """Play both kinds in ``home`` until they end as ``how`` says."""
    from scripts.swarm import seat_words_smoke as smoke

    programs = home / "programs"
    programs.mkdir(parents=True)
    (programs / "herdr").write_text(HERDR)
    (programs / "herdr").chmod(0o755)
    environ = {
        "HOME": str(home),
        "AGENTIHOOKS_HOME": str(home / ".agentihooks"),
        "PATH": f"{programs}{os.pathsep}{os.environ['PATH']}",
        "PYTHONPATH": str(smoke.ROOT),
    }
    command = [sys.executable, "-c", PLAYED, how]
    return subprocess.run(command, cwd=smoke.ROOT, env=environ, capture_output=True, text=True, timeout=120)


def looked(home: Path) -> None:
    """The look a hive takes every ten minutes, on a computer whose home is ``home``."""
    from scripts.swarm import seat_words_smoke as smoke

    with (
        patch.dict(os.environ, {"HOME": str(home)}),
        patch.object(smoke, "checked_at", 0.0),
        patch.object(smoke, "image", return_value=""),
        contextlib.redirect_stderr(io.StringIO()),
    ):
        smoke.after_update(None, 1_000_000.0)


def logins(home: Path) -> list[Path]:
    """The access files of the throwaway computers below ``home``."""
    from scripts.swarm import seat_words_smoke as smoke

    return sorted((home / "scratchpad").rglob(smoke.login.CREDENTIALS))


def holds() -> bool:
    """Whether no ending leaves an access file: a red and a stopped run at once, a killed one after the hive's look."""
    with TemporaryDirectory() as name:
        for how, code in ENDINGS.items():
            home = Path(name) / how
            if ended(home, how).returncode != code or (home / "late").exists():
                return False
            if how == "killed":
                looked(home)
            if logins(home):
                return False
    return True
