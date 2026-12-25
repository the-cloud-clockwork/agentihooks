"""Live check that a stop signal in the middle of a ledger call ends the program, asked of the installed ledger client
in a new process that signals itself. No ledger is contacted."""

import io
import os
import signal
import subprocess
import sys
import time
from email.message import Message
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, NoReturn, cast
from unittest.mock import patch
from urllib.error import HTTPError

ROOT = Path(__file__).resolve().parents[2]
SECONDS = 60
STOPPED = 143
SLUG = "probe"
PLAY = """
from scripts.feature_checks import ledger_stop_order

ledger_stop_order.play()
"""


def _stop(*_: object) -> NoReturn:
    sys.exit(STOPPED)


def _refuse(*_: object) -> NoReturn:
    raise HTTPError("http://ledger", 409, "Conflict", Message(), io.BytesIO(b"moved"))


def _cut(*_: object) -> None:
    os.kill(os.getpid(), signal.SIGTERM)
    time.sleep(SECONDS)


def play() -> None:
    """Read a ledger that refuses, which must raise its ledger error, then one whose read a stop signal cuts, which
    must end this process with the code of the signal handler."""
    from scripts.swarm import ledger_client

    ledger, client = cast(Any, ledger_client)._ledger(), cast(Any, ledger_client.LedgerClient())
    signal.signal(signal.SIGTERM, _stop)
    with patch.object(ledger, "request", _refuse):
        try:
            client.state(SLUG)
        except ledger_client.LedgerRefused as refused:
            if str(refused) != f"ledger {SLUG}: server refused: 409 moved":
                raise
        else:
            sys.exit("the ledger refusal was lost")
    with patch.object(ledger, "request", _cut):
        client.state(SLUG)


def ended(code: str = PLAY) -> int:
    """The exit code of a new process that runs ``code`` in an empty home."""
    with TemporaryDirectory() as home:
        command = [sys.executable, "-c", code]
        env = {"HOME": home, "PATH": ""}
        return subprocess.run(command, cwd=ROOT, env=env, capture_output=True, timeout=SECONDS).returncode


def kept() -> bool:
    """Whether the refusal became its ledger error and the stop signal ended the process with its handler's code."""
    return ended() == STOPPED
