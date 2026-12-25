"""Live check that the scheduler lease of the swarms' seat crons names who holds it, read from the store this session's
swarms run on."""

import time
from typing import Any, cast

RECENT_S = 2 * 3600


def named() -> bool:
    """Whether every seat cron lease held in the last two hours names a machine and the front door seat of its swarm. A
    swarm that dispatched nothing since is not judged; one swarm must be."""
    from scripts.scheduler.lease import held_by
    from scripts.swarm import seat_crons
    from scripts.swarm import store as stores

    now = time.time()
    store: Any = cast(Any, stores).connect()
    rows = [
        (on.seat, held_by(cast(seat_crons.Documented, on).document(), now)) for on in seat_crons.documents(store)
    ]
    judged = [(seat, row) for seat, row in rows if row.get("at", row.get("until", 0)) > now - RECENT_S]
    return bool(judged) and all(row["machine"] and row["seat"] == seat for seat, row in judged)
