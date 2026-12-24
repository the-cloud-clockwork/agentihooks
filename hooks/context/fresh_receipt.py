"""Write fresh session receipts for pending fixes at the session start, or later when the store did not answer then.

A start the store did not answer leaves a file named after the session and the tries made, holding its start time. Its
age is the time since the last try.
"""

import os
import re
import time
from pathlib import Path
from typing import Any

GAPS_S = (60, 300, 900)
LIMIT_S = 60
KEEP_S = 86400
STARTUP = "startup"


def _path(session: str, tries: int) -> Path:
    from hooks.config import AGENTIHOOKS_HOME

    return AGENTIHOOKS_HOME / "fresh_receipt" / f"{re.sub(r'[^A-Za-z0-9_@-]', '_', session)}.{tries}"


def _keep(session: str, started_ms: int) -> None:
    """Keep the start cut to its second, the unit a checkout's move is known in, so a move after it always refuses."""
    path, now = _path(session, 0), time.time()
    path.parent.mkdir(parents=True, exist_ok=True)
    for old in path.parent.iterdir():
        if now - old.stat().st_mtime > KEEP_S:
            old.unlink(missing_ok=True)
    path.write_text(str(started_ms // 1000 * 1000))
    os.utime(path, (now, now))


def _record(session: str, source: str, started_ms: int) -> list[dict[str, Any]]:
    from scripts.swarm import fresh_proof
    from scripts.swarm import store as stores

    module: Any = stores
    store: Any = module.connect()
    return fresh_proof.record(store.redis, session, source, started_ms)


def run(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Record a receipt for every pending fix this freshly started session can prove."""
    from scripts.storage.errors import StoreError
    from scripts.swarm.store import SwarmError

    session: str = payload.get("session_id", "")
    source: str = payload.get("source", "")
    started_ms = int(time.time() * 1000)
    try:
        return _record(session, source, started_ms)
    except (StoreError, SwarmError):
        if session and source == STARTUP:
            _keep(session, started_ms)
        raise


def retry(payload: dict[str, Any]) -> None:
    """Start the next try of a session whose start the store did not answer, once it is due, in its own process."""
    session: str = payload.get("session_id", "")
    tries = next((tries for tries in range(len(GAPS_S)) if _path(session, tries).exists()), None)
    if tries is None:
        return
    path, now = _path(session, tries), time.time()
    try:
        if now - path.stat().st_mtime < GAPS_S[tries]:
            return
        os.utime(path, (now, now))
        path.rename(_path(session, tries + 1))
    except FileNotFoundError:
        return
    from hooks._async import fork_and_call

    fork_and_call(late, session, tries + 1, timeout_sec=LIMIT_S, task_name="fresh-receipt")


def late(session: str, tries: int) -> None:
    """One later try: record with the original start, and end the tries once the store answered."""
    from hooks.common import log

    path = _path(session, tries)
    receipts = _record(session, STARTUP, int(path.read_text()))
    path.unlink(missing_ok=True)
    for receipt in receipts:
        log("fresh session receipt", {"task": receipt["task"], "passed": receipt["passed"], "try": tries})
