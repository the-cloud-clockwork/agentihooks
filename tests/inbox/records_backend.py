"""A pytest plugin that runs a test file with every fake Redis it opens kept in NATS records.

The records live at AGENTIHOOKS_TEST_RECORDS_URL; no key may be left in a fake Redis when a test ends.
"""

import itertools
import os
import time
import weakref
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

URL_ENV = "AGENTIHOOKS_TEST_RECORDS_URL"
STORED_ENV = "AGENTIHOOKS_TEST_RECORDS_STORED"
URL, STORED = (os.environ.get(name, "") for name in (URL_ENV, STORED_ENV))
_numbers = itertools.count()
_buses: list[Any] = []


def _bus(url: str) -> Any:
    from scripts.events.config import BusConfig
    from scripts.events.factory import open_bus

    if not _buses:
        _buses.append(open_bus(BusConfig(backend="nats", url=url)))
    return _buses[0]


@pytest.fixture(autouse=True)
def records_client() -> Iterator[None]:
    """Its own patches, because a test may undo the ones pytest shares with it. A test that moves time.time moves the
    clock of the records with it."""
    import fakeredis

    from scripts.inbox import records
    from scripts.inbox.record_bell import Bell
    from scripts.inbox.record_client import GATE, ON_RECORDS, StoreClient, StorePipeline
    from scripts.inbox.record_layout import HEADS
    from scripts.inbox.record_store import Answering

    if not URL:
        yield
        return
    opened = fakeredis.FakeRedis
    stores: weakref.WeakKeyDictionary[Any, Answering] = weakref.WeakKeyDictionary()
    buckets: list[str] = []
    plain: list[Any] = []

    class Client(StoreClient):
        def flushall(self) -> bool:
            for held in (self.store.records, self.store.records.logins):
                for key in held.notes(HEADS):
                    held.run(lambda step, key=key: step.drop(key))
            return True

        flushdb = flushall

    def fake(*args: Any, server: Any = None, **kwargs: Any) -> Any:
        server = server or fakeredis.FakeServer()
        if server not in stores:
            buckets.append(f"swarm-{os.getpid()}-{next(_numbers)}")
            stores[server] = Answering(_bus(URL), buckets[-1], f"{buckets[-1]}-logins")
            stores[server].provision()
            stores[server].run(lambda step: step.put(GATE, ON_RECORDS.encode()))
            plain.append(opened(server=server, decode_responses=True))
        return Client(opened(*args, server=server, **kwargs), lambda: stores[server])

    def stack(pipe: StorePipeline) -> list[Any]:
        return [((name.upper(), *args), options) for name, args, options in pipe.calls]

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(fakeredis, "FakeRedis", fake)
        patch.setattr(fakeredis, "FakeStrictRedis", fake)
        patch.setattr(StorePipeline, "command_stack", property(stack), raising=False)
        patch.setattr(records, "boot_s", lambda: time.time())
        patch.setattr(records, "CLOCK_S", float("inf"))
        patch.setattr(Bell, "connection", property(lambda bell: bell if bell.subscribed else None), raising=False)
        yield
    stored = 0
    for bucket in buckets:
        stored -= 1
        for stream in (f"KV_{bucket}", f"KV_{bucket}-logins"):
            stored += _buses[0]._loop.run(_buses[0]._js.stream_info(stream)).state.last_seq
            _buses[0]._loop.run(_buses[0]._js.delete_stream(stream))
    with Path(STORED).open("a") as log:
        log.write(f"{stored}\n")
    left = [key for client in plain for key in client.keys("*")]
    assert not left, f"keys left in Redis: {left[:5]}"
