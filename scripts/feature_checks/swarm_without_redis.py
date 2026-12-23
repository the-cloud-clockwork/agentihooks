"""Live check of the swarm without Redis: once the gate says the keys are in NATS, a client that was
given no Redis reads them. Before that it says so and passes. It writes nothing."""

import os
from importlib import import_module

from scripts.inbox.record_client import StoreClient, open_records
from scripts.swarm.keyspace import ROOT


def main() -> int:
    import_module("hooks.config")
    if os.environ.get("AGENTIHOOKS_SWARM_STORE") != "records":
        print("this host has the records switched off, so its swarm still uses Redis")
        return 0
    client = StoreClient(None, open_records)
    if not client.answers():
        print("the swarm's keys are in Redis, so the swarm still needs one")
        return 0
    client.exists(f"{ROOT}:swarms")
    print("the swarm's keys are read from NATS with no Redis")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
