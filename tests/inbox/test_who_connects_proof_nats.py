"""Proof only, never lands: which code of a hook opens a connection to NATS."""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests.inbox.test_hook_connections_nats import CALL, CHECKOUT, WORKER, Counted, door, settings

__all__ = ["door"]
TRACE = """
import os, socket, sys, traceback
real = socket.socket.connect
def connect(sock, address):
    with open(os.environ["PROBE_LOG"], "a") as log:
        log.write(f"\\n#### {sys.argv} {address}\\n")
        for frame in sys._current_frames().values():
            for each in traceback.extract_stack(frame):
                if "agentihooks/agentihooks" in each.filename and ".venv" not in each.filename:
                    log.write(f"{each.filename.split('agentihooks/')[-1]}:{each.lineno} {each.name}\\n")
    return real(sock, address)
socket.socket.connect = connect
"""


@pytest.mark.parametrize("event", ["PreToolUse", "PostToolUse", "UserPromptSubmit", "Stop"])
@pytest.mark.parametrize("first", ["first", "second"])
def test_who_connects(door: Counted, tmp_path: Path, event: str, first: str) -> None:
    (tmp_path / "site").mkdir()
    (tmp_path / "site" / "sitecustomize.py").write_text(TRACE)
    seen = tmp_path / ".agentihooks" / "first-read" / "s1"
    seen.parent.mkdir(parents=True)
    seen.touch()
    payload = {**CALL, "hook_event_name": event, "session_id": "s1", "cwd": str(tmp_path), "tool_response": {}}
    payload["prompt"] = "hello"
    kept = {name: os.environ[name] for name in ("PATH", "LANG", "LD_LIBRARY_PATH") if name in os.environ}
    env = {**kept, **settings(door.url, tmp_path), **WORKER, "PYTHONPATH": str(tmp_path / "site")}
    env["PROBE_LOG"] = str(tmp_path / "log")
    said = []
    for _ in range(1 if first == "first" else 2):
        (tmp_path / "log").write_text("")
        before, begun = door.came, time.monotonic()
        done = subprocess.run(
            [sys.executable, "-m", "hooks"],
            cwd=CHECKOUT,
            env=env,
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            timeout=50,
        )
        said.append((done.returncode, door.came - before, round(time.monotonic() - begun, 2), done.stderr[-600:]))
    pytest.fail(f"SEEN {event} {first} {said}\n" + (tmp_path / "log").read_text()[-9000:])
