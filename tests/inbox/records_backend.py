"""A pytest plugin that runs a test file with every fake Redis and store double it opens kept in NATS records.

The records live at AGENTIHOOKS_TEST_RECORDS_URL; no key may be left in a fake Redis when a test ends.
"""

import itertools
import os
import subprocess
import sys
import time
import weakref
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
URL_ENV = "AGENTIHOOKS_TEST_RECORDS_URL"
STORED_ENV = "AGENTIHOOKS_TEST_RECORDS_STORED"
SHARE_ENV = "AGENTIHOOKS_TEST_RECORDS_SHARE"
URL, STORED, SHARE = (os.environ.get(name, "") for name in (URL_ENV, STORED_ENV, SHARE_ENV))
_numbers = itertools.count()
_buses: list[Any] = []


def _bus(url: str) -> Any:
    from scripts.events.config import BusConfig
    from scripts.events.factory import open_bus

    if not _buses:
        _buses.append(open_bus(BusConfig(backend="nats", url=url)))
    return _buses[0]


@contextmanager
def opened(url: str, name: str) -> Iterator[Any]:
    """A client of the store whose keys live in new records called name at url."""
    from scripts.events.config import BusConfig
    from scripts.events.factory import open_bus
    from scripts.inbox.record_client import GATE, ON_RECORDS, StoreClient
    from scripts.inbox.record_store import Answering

    bus = open_bus(BusConfig(backend="nats", url=url))
    try:
        records = Answering(bus, name)
        records.provision()
        records.run(lambda step: step.put(GATE, ON_RECORDS.encode()))
        yield StoreClient(None, lambda: records)
    finally:
        bus.close()


def shares(name: str, count: int) -> list[str]:
    """The test file name as count shares for hold, each of every count-th test, so that none runs for long."""
    return [f"{name}@{number}/{count}" for number in range(1, count + 1)]


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    if SHARE:
        number, count = map(int, SHARE.split("/"))
        items[:] = items[number - 1 :: count]


def hold(url: str, name: str, stored: Path, left_out: Iterable[str] = ()) -> None:
    """Run the test file name, or one of its shares, again with its keys in records at url, without the tests in
    left_out."""
    name, _, share = name.partition("@")
    command = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "no:xdist", "--tb=short"]
    command += ["-p", "tests.inbox.records_backend", name, *(f"--deselect={test}" for test in left_out)]
    environ = {**os.environ, URL_ENV: url, STORED_ENV: str(stored), SHARE_ENV: share}
    found = subprocess.run(command, cwd=ROOT, env=environ, capture_output=True, text=True)
    print(found.stdout[-12000:], found.stderr[-2000:])
    assert found.returncode == 0
    assert sum(int(line) for line in stored.read_text().split()) > 0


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
    from tests.store_double import StoreServer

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
                assert isinstance(held, Answering)
                for key in held.notes(HEADS):
                    held.run(lambda step, key=key: step.drop(key))
            return True

        flushdb = flushall

    def kept(server: Any) -> Answering:
        if server not in stores:
            buckets.append(f"swarm-{os.getpid()}-{next(_numbers)}")
            stores[server] = Answering(_bus(URL), buckets[-1], f"{buckets[-1]}-logins")
            stores[server].provision()
            stores[server].run(lambda step: step.put(GATE, ON_RECORDS.encode()))
        return stores[server]

    def fake(*args: Any, server: Any = None, **kwargs: Any) -> Any:
        server = server or fakeredis.FakeServer()
        if server not in stores:
            plain.append(opened(server=server, decode_responses=True))
        records = kept(server)
        return Client(opened(*args, server=server, **kwargs), lambda: records)

    def stack(pipe: StorePipeline) -> list[Any]:
        return [((name.upper(), *args), options) for name, args, options in pipe.calls]

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(fakeredis, "FakeRedis", fake)
        patch.setattr(fakeredis, "FakeStrictRedis", fake)
        patch.setattr(StoreServer, "records", kept)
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
