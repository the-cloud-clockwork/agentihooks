"""Live check of the swarm without Redis: once the gate says the keys are in NATS, a client whose Redis address leads
nowhere reads them. Before that it says so and passes. It writes nothing."""

import os
from importlib import import_module
from typing import Any

from scripts.inbox.record_client import StoreClient, open_records
from scripts.swarm.keyspace import ROOT

NOWHERE = "redis://127.0.0.1:1/0"


def main() -> int:
    import_module("hooks.config")
    if os.environ.get("AGENTIHOOKS_SWARM_STORE") != "records":
        print("this host has the records switched off, so its swarm still uses Redis")
        return 0
    redis: Any = import_module("scripts.storage.redis_backend").redis
    client = StoreClient(redis.Redis.from_url(NOWHERE), open_records)
    if not client.answers():
        print("the swarm's keys are in Redis, so the swarm still needs one")
        return 0
    client.exists(f"{ROOT}:swarms")
    print("the swarm's keys are read from NATS with no Redis")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
