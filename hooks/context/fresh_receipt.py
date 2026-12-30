"""Write fresh session receipts for pending fixes at the session start, or later when the store did not answer then."""

import time
from typing import Any

from hooks import state_file
from hooks.common import log  # pyright: ignore[reportUnknownVariableType]

GAPS_S = (60, 300, 900)
LIMIT_S = 60
KEEP_S = 86400
KIND = "fresh-receipt"
STARTUP = "startup"


def _keep(session: str, started_ms: int) -> None:
    """Keep the start cut to its second, the unit a checkout's move is known in, so a move after it always refuses."""
    kept = {"started_ms": started_ms // 1000 * 1000, "tries": 0, "tried": time.time()}
    state_file.update(KIND, session, KEEP_S, lambda state: state.update(kept))


def _due(state: dict[str, Any]) -> bool:
    if not state:
        return False
    tries: int = state["tries"]
    tried: float = state["tried"]
    return tries < len(GAPS_S) and time.time() - tried >= GAPS_S[tries]


def _record(session: str, source: str, started_ms: int) -> list[dict[str, Any]]:
    from scripts.swarm import fresh_proof
    from scripts.swarm import store as stores

    module: Any = stores
    store: Any = module.connect()
    return fresh_proof.record(store.redis, session, source, started_ms)


def run(payload: dict[str, Any], started_ms: int | None = None) -> list[dict[str, Any]]:
    """Record a receipt for every pending fix this freshly started session can prove."""
    from scripts.storage.errors import StoreError
    from scripts.swarm.store import SwarmError

    session: str = payload.get("session_id", "")
    source: str = payload.get("source", "")
    if started_ms is None:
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
    if not _due(state_file.read(KIND, session, KEEP_S)):
        return
    claimed: dict[str, Any] = {}

    def claim(state: dict[str, Any]) -> None:
        if _due(state):
            state.update(tries=state["tries"] + 1, tried=time.time())
            claimed.update(state)

    state_file.update(KIND, session, KEEP_S, claim)
    if not claimed or state_file.read(KIND, session, KEEP_S) != claimed:
        return
    from hooks._async import fork_and_call

    fork_and_call(late, session, claimed["started_ms"], timeout_sec=LIMIT_S, task_name="fresh-receipt")


def late(session: str, started_ms: int) -> None:
    """One later try: record with the original start, and end the tries once the store answered."""
    receipts = _record(session, STARTUP, started_ms)
    state_file.drop(KIND, session)
    for receipt in receipts:
        log("fresh session receipt", {"task": receipt["task"], "passed": receipt["passed"]})
