"""Live check that the place kept for a waiting handoff is a registered hold that lets go once it is retired, and that
the controller may remove the reader of the ranking, played over a store held in memory."""

import json
from typing import Any

HOLD = "swarm_priority.hold"
READER = "hub-handoff-ranking"


def lets_go() -> bool:
    """Whether the hold is registered, keeps the place while it is live and keeps none once it is retired."""
    from scripts import seat_priority
    from scripts.hive import nats_grant
    from scripts.swarm import fresh_proof, hold_expiry, lease, swarm_priority
    from scripts.swarm.store import RedisStore, SwarmConfig

    spec = hold_expiry.HOLDS.get(HOLD)
    if spec is None or READER not in nats_grant.HUB_READERS:
        return False
    slug = "probe"
    store: Any = RedisStore(fresh_proof.memory_client())
    store.create(SwarmConfig(slug, "/repo", 3, 3, max_plan=3, max_agents=3))
    store.put_handoff(slug, "older", "continuation", envelope={"reason": "quota"})
    now_ms = lease.now_ms(store)
    swarm_priority.publish(store, slug, [{"task": "older", "lane": "eng", "at": now_ms - 1}], now_ms)

    def held() -> str:
        request = seat_priority.Request(f"{slug}/new", "ci")
        return swarm_priority.hold(store, slug, request, now_ms, "new", dry_run=True)

    before = held()
    store.redis.set(f"{hold_expiry.KEY}:{HOLD}", json.dumps({"metric": spec.metric, "status": hold_expiry.RETIRED}))
    return "waiting handoff older" in before and held() == ""
