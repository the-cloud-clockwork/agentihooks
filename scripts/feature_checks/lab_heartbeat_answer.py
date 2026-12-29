"""Live check that a malformed heartbeat answer costs a lab unit one beat and no more, played by the installed worker
over made up scheduler answers held in memory. No server is asked and no unit is run."""

import json
import threading
import urllib.error
from collections.abc import Mapping
from contextlib import redirect_stderr
from email.message import Message
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from scripts.feature_checks import loaded_modules

SECONDS, BEAT_S = 10.0, 0.01
MALFORMED = ("no json", "null", "{}")
JOB, TOKEN, URL = "the probe's job", "the probe's token", "https://probe.invalid"
GRANT = {
    "job": JOB,
    "token": TOKEN,
    "head": "head",
    "kind": "test",
    "key": "probe",
    "members": ["tests/test_probe.py"],
    "slots": 1,
    "expires_ms": 1,
    "base": "base",
    "grader": "grader",
}


def goes_on() -> bool:
    """Whether the beats go on after each malformed answer, each told in one line without token or address, and end at
    the first refused token, after which the unit asks the scheduler nothing more."""
    with loaded_modules.lent(loaded_modules.absent()):
        from scripts.ci_lab import worker, worker_memory

    answers = [*MALFORMED, json.dumps({"expires_ms": 2})]
    refused, later, said = threading.Event(), threading.Event(), StringIO()

    class Scheduler(worker.Client):
        """A scheduler that grants one unit, gives the answers to its heartbeats and then refuses its token."""

        def _send(self, path: str, body: Mapping[str, object] | None) -> dict[str, Any]:
            if path == "/lease":
                return {"leases": [GRANT]}
            beat = path == "/heartbeat"
            if beat and answers:
                return json.loads(answers.pop(0))
            (refused if beat and not refused.is_set() else later).set()
            raise urllib.error.HTTPError(self.url + path, worker.REFUSED, "refused", Message(), None)

    def unit(_: worker.Lease, root: Path) -> worker.Finished:
        """Run until the token is refused and a few beats longer."""
        refused.wait(SECONDS)
        later.wait(BEAT_S * 10)
        return worker.Finished("passed", root, root)

    with TemporaryDirectory() as runs, redirect_stderr(said):
        pod = worker.Worker(
            Scheduler(URL), {"test": unit}, "probe", 1, Path(runs), heartbeat_s=BEAT_S, memory_bytes=1 << 40
        )
        pod.run_once()
        pod.drain()
        pod.pool.shutdown()
    told = said.getvalue()
    ended = refused.is_set() and not later.is_set()
    skipped = [line for line in told.splitlines() if JOB in line and not line.startswith(worker_memory.PREFIX)]
    return ended and len(skipped) == len(MALFORMED) and TOKEN not in told and URL not in told
