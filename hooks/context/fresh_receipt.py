"""Write fresh session receipts for pending fixes from the session start path."""

import time


def run(payload: dict) -> list[dict]:
    """Record a receipt for every pending fix this freshly started session can prove."""
    from scripts.swarm import fresh_proof
    from scripts.swarm.store import connect

    return fresh_proof.record(
        connect().redis,
        payload.get("session_id", ""),
        payload.get("source", ""),
        int(time.time() * 1000),
    )
