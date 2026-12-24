"""The hub hands a start the controller placed on a hive to one pod of that hive."""

from dataclasses import asdict
from typing import Any

from scripts.hive import starts
from scripts.hive.orders import Orders
from scripts.swarm import lease
from scripts.swarm.store import RedisStore


def claim(store: RedisStore, slug: str, request: dict[str, Any]) -> dict[str, Any] | None:
    """The start for the first pod that asks, for the same pod again and for the next one once that pod is gone; None
    for any other pod or hive, for another execution and past the start's deadline."""
    from scripts.storage.errors import Changed

    redis: Any = store.redis
    now, pod = lease.now_ms(store), request["pod"]
    start = starts.placed(store, slug).get(request["task"])
    if start is None or (start.hive, start.execution_id) != (request["hive"], request["execution"]):
        return None
    if now >= start.expires_at:
        return None
    key = starts.claim_key(store, start)
    with redis.pipeline() as pipe:
        while True:
            try:
                pipe.watch(key)
                holder = pipe.get(key)
                if holder not in (None, pod) and redis.exists(Orders(redis).pod(start.hive, holder)):
                    return None
                pipe.multi()
                pipe.set(key, pod, px=start.expires_at - now)
                pipe.execute()
                return asdict(start)
            except Changed:
                continue
