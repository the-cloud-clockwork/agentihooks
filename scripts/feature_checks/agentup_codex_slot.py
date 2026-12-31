"""Live check that ``agentup`` of the managed shell block starts Claude or Codex on the slot asked for, over an older
function of the same name, and that a slot number stays with its Codex account."""

import os
import subprocess
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from scripts import codex_slots, install

STARTS = {
    "agentup --slot 3 -r": "claude --route claude-ai --slot 3 -r",
    "agentup --codex --slot 2 -r": "codex --slot 2 resume",
    "agentup -m one --codex": "codex -m one",
}


def _started(home: Path) -> dict[str, str]:
    """What each typed line hands to a stand in for agentihooks, in a shell that reads the installed block."""
    rc = home / "shellrc"
    rc.write_text("agentup() { echo older; }\n")
    stub = home / "agentihooks"
    stub.write_text('#!/usr/bin/env bash\necho "$*"\n')
    stub.chmod(0o755)
    with (
        patch.object(install, "_BASHRC", rc),
        patch.object(install, "_ENV_FILE_DST", home / "state" / ".env"),
        redirect_stdout(StringIO()),
    ):
        install._update_bashrc_block()  # pyright: ignore[reportPrivateUsage]
    env = {"HOME": str(home), "PATH": f"{home}:{os.environ['PATH']}"}
    found: dict[str, str] = {}
    for typed in STARTS:
        script = f'. "{rc}" 2>/dev/null; {typed}'
        done = subprocess.run(
            ["bash", "--noprofile", "--norc", "-c", script], env=env, capture_output=True, text=True, timeout=20
        )
        found[typed] = done.stdout.strip()
    return found


def picked() -> bool:
    """Whether every line starts what it names and a later account leaves the earlier numbers as they are."""
    with TemporaryDirectory() as folder, patch.dict(os.environ, {"AGENTIHOOKS_HOME": folder}):
        codex_slots.number(["one", "two"])
        numbers = codex_slots.number(["three", "one"])
        return numbers == {"one": 1, "two": 2, "three": 3} and _started(Path(folder)) == STARTS
