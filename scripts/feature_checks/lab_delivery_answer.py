"""Live check that a malformed answer to a delivery call costs a finished lab unit one more try and never the unit,
played by the installed worker over made up answers held in memory. No server is asked and no unit is run."""

import json
import threading
import urllib.error
import urllib.request
from contextlib import redirect_stderr
from email.message import Message
from io import BytesIO, StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import urlsplit

from scripts.feature_checks import loaded_modules
from scripts.feature_checks.lab_heartbeat_answer import GRANT, JOB, URL

TOKEN, STORE = "probe-token", "https://store.invalid"
MALFORMED = (b"", b"no json", b"null", b"[]")
UPLOAD, COMPLETE = "/upload-url", "/complete"
ANSWERS = {
    "/lease": json.dumps({"leases": [{**GRANT, "token": TOKEN}]}).encode(),
    "/heartbeat": json.dumps({"expires_ms": 2}).encode(),
    UPLOAD: json.dumps({"url": f"{STORE}/object"}).encode(),
    COMPLETE: json.dumps({"completed": True}).encode(),
}


class _AtOnce(threading.Event):
    """An abandoned event whose backoffs take no time."""

    def wait(self, timeout: float | None = None) -> bool:
        return self.is_set()


def _delivered(malformed: dict[str, list[bytes]], refused: bool) -> tuple[list[str], str]:
    """The delivery calls of one finished unit in order and what the worker said, over a scheduler that first gives
    each route its malformed answers, or that refuses the unit's token."""
    with loaded_modules.lent(loaded_modules.absent()):
        from scripts.ci_lab import worker, worker_memory

    calls: list[str] = []

    def answered(request: urllib.request.Request, timeout: float) -> BytesIO:
        route = "put" if request.full_url.startswith(STORE) else urlsplit(request.full_url).path
        if route in ("/lease", "/heartbeat"):
            return BytesIO(ANSWERS[route])
        calls.append(route)
        if refused:
            raise urllib.error.HTTPError(URL + route, worker.REFUSED, "refused", Message(), None)
        return BytesIO(malformed[route].pop(0) if malformed.get(route) else ANSWERS.get(route, b""))

    def unit(_: worker.Lease, root: Path) -> worker.Finished:
        kept = root / "kept"
        kept.write_text("kept")
        return worker.Finished("passed", kept, kept)

    said = StringIO()
    with TemporaryDirectory() as runs, redirect_stderr(said), patch.object(urllib.request, "urlopen", answered):
        pod = worker.Worker(
            worker.Client(URL), {"test": unit}, "probe", 1, Path(runs), abandoned=_AtOnce(), memory_bytes=1 << 40
        )
        pod.run_once()
        pod.drain()
        pod.pool.shutdown()
    return calls, "\n".join(line for line in said.getvalue().splitlines() if not line.startswith(worker_memory.PREFIX))


def tried_again() -> bool:
    """Whether a finished unit is delivered whole after every malformed answer, each told in one line without token or
    address, and a refused token ends its delivery at the first call without a word."""
    calls, told = _delivered({UPLOAD: [*MALFORMED, b"{}"], COMPLETE: [*MALFORMED]}, refused=False)
    wanted = [UPLOAD] * (len(MALFORMED) + 2) + ["put", UPLOAD, "put"] + [COMPLETE] * (len(MALFORMED) + 1)
    named = told.count(f"answer to {UPLOAD}") == len(MALFORMED) + 1 and told.count(COMPLETE) == len(MALFORMED)
    silent = not any(secret in told for secret in (TOKEN, URL, STORE, JOB))
    return calls == wanted and named and silent and _delivered({}, refused=True) == ([UPLOAD], "")
