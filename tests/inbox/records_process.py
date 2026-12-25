"""The swarm's keys on a real NATS server, for tests whose child processes open the store themselves."""

import atexit
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from scripts.events.config import ROOT_BUS_FILE, BusConfig
from tests.events.nats_server import running

TRIES = 5


def client(url: str) -> Any:
    """A client of the records at url, which connects with its first command."""
    from scripts.events.factory import open_bus
    from scripts.inbox.record_client import BUCKET, LOGIN_BUCKET, StoreClient
    from scripts.inbox.record_store import Answering

    def records() -> Answering:
        bus = open_bus(BusConfig(backend="nats", url=url, provision=False))
        atexit.register(bus.close)
        return Answering(bus, BUCKET, LOGIN_BUCKET)

    return StoreClient(None, records)


@contextmanager
def served(folder: Path) -> Iterator[tuple[Any, str]]:
    """A client of the records of a server of its own, and the url at which other processes reach them."""
    from scripts.events.factory import open_bus
    from scripts.inbox.record_client import BUCKET, GATE, LOGIN_BUCKET, ON_RECORDS, StoreClient
    from scripts.inbox.record_store import Answering

    with running(folder / "nats") as url:
        bus = open_bus(BusConfig(backend="nats", url=url))
        try:
            records = Answering(bus, BUCKET, LOGIN_BUCKET)
            records.provision()
            records.run(lambda step: step.put(GATE, ON_RECORDS.encode()))
            yield StoreClient(None, lambda: records), url
        finally:
            bus.close()


def child_environ(home: Path, url: str) -> dict[str, str]:
    """What opens the same records in a child process and nothing else on the bus: the root login a hive saves in its
    home, and a Redis that is gone."""
    saved = home / ROOT_BUS_FILE
    saved.parent.mkdir(parents=True, exist_ok=True)
    saved.write_text(f"AGENTIHOOKS_BUS=nats\nAGENTIHOOKS_BUS_URL={url}\nAGENTIHOOKS_BUS_BIND=1\n")
    return {
        "AGENTIHOOKS_HOME": str(home),
        "AGENTIHOOKS_SWARM_STORE": "records",
        "AGENTIHOOKS_SWARM_REDIS_URL": "redis://127.0.0.1:1/0",
    }


def answered[T](home: Path, run: Callable[[], T]) -> T:
    """What run gives when no hook in it gave up on a NATS slower than its short limit, which leaves a mark in home."""
    for _ in range(TRIES):
        found = run()
        gave_up = [*(home / "swarm").glob("nats-*")]
        if not gave_up:
            return found
        for mark in gave_up:
            mark.unlink()
    raise AssertionError(f"a hook gave up on NATS {TRIES} times in a row")
