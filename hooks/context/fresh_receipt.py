"""Write fresh session receipts for pending fixes from the session start path."""

import time
from typing import Any


def run(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Record a receipt for every pending fix this freshly started session can prove."""
    from scripts.swarm import fresh_proof
    from scripts.swarm import store as stores

    module: Any = stores
    store: Any = module.connect()
    session: str = payload.get("session_id", "")
    source: str = payload.get("source", "")
    return fresh_proof.record(store.redis, session, source, int(time.time() * 1000))
