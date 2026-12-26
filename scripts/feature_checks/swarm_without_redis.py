"""Live check of the swarm without Redis: this host's swarm keys are read from NATS records. It writes nothing."""

from importlib import import_module

from scripts.inbox.record_client import StoreClient, open_records
from scripts.storage.errors import StoreError
from scripts.swarm.keyspace import ROOT


def main() -> int:
    import_module("hooks.config")
    try:
        StoreClient(open_records).exists(f"{ROOT}:swarms")
    except StoreError as error:
        print(f"the swarm's keys cannot be read from NATS: {error}")
        return 1
    print("the swarm's keys are read from NATS with no Redis")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
