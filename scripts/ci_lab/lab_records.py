"""Where the lab keeps its state: Redis, or its own bucket of NATS records once `CI_LAB_STATE_ON_BUS` is the string true.

The setting is read once, when a process starts. The hub reads it too and then creates the bucket with its gate, because
the lab's login may not create streams. Nothing is copied from Redis: the lab starts empty."""

import sys
from collections.abc import Mapping
from dataclasses import replace
from typing import Any

from scripts.events.bus import Bus
from scripts.events.record_names import GATE, LAB_BUCKET

__all__ = ["MOST_BYTES", "SWITCH", "opened", "provision"]

SWITCH = "CI_LAB_STATE_ON_BUS"
MOST_BYTES = 3 << 30


class _Unnamed:
    """Stands where the Redis client would: a gate that no longer names the records never sends the lab to Redis."""

    def __getattr__(self, name: str) -> Any:
        from redis.exceptions import ConnectionError as RedisConnectionError

        raise RedisConnectionError(f"the gate of {LAB_BUCKET} does not say that the lab's state is there")


def opened(environ: Mapping[str, str], url: str) -> Any:
    """The client of the lab's state: Redis at url, or the lab's bucket. A bucket that is missing, or whose gate does
    not name the records, raises a Redis connection error."""
    if environ.get(SWITCH) != "true":
        import redis

        factory: Any = redis.Redis
        return factory.from_url(url, decode_responses=True)
    from scripts.events.config import BusConfig
    from scripts.events.factory import open_bus
    from scripts.inbox.record_client import StoreClient
    from scripts.inbox.record_store import Answering

    bus = open_bus(replace(BusConfig.from_environ(environ), provision=False, scoped=False))
    client = StoreClient(_Unnamed(), lambda: Answering(bus, LAB_BUCKET))
    client.ping()
    return client


def provision(bus: Bus, environ: Mapping[str, str]) -> None:
    """With the setting on, create the lab's bucket where it is missing, then its gate; one that exists stays as it is.
    A failure is named and never keeps the hub from starting."""
    if environ.get(SWITCH) != "true":
        return
    try:
        from scripts.inbox.record_client import ON_RECORDS
        from scripts.inbox.record_store import Answering
        from scripts.inbox.records import Step

        def named(step: Step) -> None:
            if step.get(GATE) is None:
                step.put(GATE, ON_RECORDS.encode())

        records = Answering(bus, LAB_BUCKET)
        records.provision(max_bytes=MOST_BYTES)
        records.run(named)
    except Exception as error:
        print(f"hub: the lab bucket {LAB_BUCKET} is not there ({type(error).__name__}: {error})", file=sys.stderr)
