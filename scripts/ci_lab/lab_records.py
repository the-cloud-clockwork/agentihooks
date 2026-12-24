"""Where the lab keeps its queue, leases and grades: the Redis `CI_LAB_REDIS_URL` names, or the NATS bucket
`ci-lab-records` once `CI_LAB_RECORDS` is the string true. Nothing is copied from one to the other."""

import sys
from collections.abc import Mapping
from dataclasses import replace
from typing import Any

from scripts.ci_lab import contract
from scripts.events.bus import Bus
from scripts.events.config import BusConfig
from scripts.events.record_names import LAB_BUCKET

__all__ = ["opened", "provision"]


def opened(environ: Mapping[str, str]) -> Any:
    """Return the client of the lab's keys. No Redis stands beside the bucket, so its gate is set before the first use."""
    if not contract.on_records(environ):
        from scripts.storage.redis_backend import redis

        factory: Any = redis.Redis
        return factory.from_url(environ[contract.REDIS_URL], decode_responses=True)
    from scripts.events.factory import open_bus
    from scripts.inbox.record_client import GATE, ON_RECORDS, StoreClient
    from scripts.inbox.record_store import Answering, as_redis
    from scripts.inbox.records import Step

    def gated(step: Step) -> None:
        if step.get(GATE) != ON_RECORDS.encode():
            step.put(GATE, ON_RECORDS.encode())

    config = replace(BusConfig.from_environ(environ), provision=False, scoped=False, reconnect=True)
    with as_redis():
        records = Answering(open_bus(config), LAB_BUCKET)
        records.run(gated)
    return StoreClient(None, lambda: records)


def provision(bus: Bus, replicas: int) -> None:
    """Create the bucket where it is missing. The hub does so at its start, because the lab's login may not create
    streams; the lab's bucket never keeps the hub from starting."""
    from scripts.inbox.record_store import Answering

    try:
        Answering(bus, LAB_BUCKET).provision(replicas)
    except Exception as error:
        print(f"hub: the lab bucket {LAB_BUCKET} is not there ({type(error).__name__}: {error})", file=sys.stderr)
