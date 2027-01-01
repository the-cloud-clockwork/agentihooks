"""Live check that a start the installed hub judges holds the place for the first waiting handoff and asks the ledger
nothing for it, over a store in memory."""

import io
from contextlib import redirect_stderr
from typing import Any, cast
from unittest.mock import Mock, patch

SLUG, WAITING = "probe", "handed-over"


def asks_nothing() -> bool:
    from scripts.hub.admission import Admission
    from scripts.seat_priority import Request
    from scripts.swarm import fresh_proof, lease, swarm_priority
    from scripts.swarm.store import RedisStore, SwarmConfig

    store: Any = RedisStore(fresh_proof.memory_client())
    store.create(SwarmConfig(SLUG, "/repo", 2, 2, max_agents=4))
    now = lease.now_ms(store)
    store.put_handoff(SLUG, WAITING, "handoff", envelope={"reason": "quota"})
    swarm_priority.publish(store, SLUG, [{"task": WAITING, "lane": "eng", "at": now}], now)
    ledger = Mock()
    hub: Any = Admission(store, ledger, cast(Any, None), lambda: now)
    request = Request(f"{SLUG}/next", "eng")
    try:
        with patch.object(Admission, "_accounts", return_value=[]), redirect_stderr(io.StringIO()):
            held = hub._swarm_priority(SLUG, request, hub._waiting_priority(SLUG), "next")
    finally:
        hub._readers.shutdown(wait=True)
    return WAITING in held and not ledger.mock_calls
