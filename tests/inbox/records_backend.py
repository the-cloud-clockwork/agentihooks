"""Runs a test file of the inbox with its keys in NATS records: every fake Redis it opens is wrapped by the client."""

import itertools
import os
import weakref
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

URL_ENV = "AGENTIHOOKS_TEST_RECORDS_URL"
STORED_ENV = "AGENTIHOOKS_TEST_RECORDS_STORED"
_numbers = itertools.count()
_buses: list[Any] = []


def _bus(url: str) -> Any:
    from scripts.events.config import BusConfig
    from scripts.events.factory import open_bus

    if not _buses:
        _buses.append(open_bus(BusConfig(backend="nats", url=url)))
    return _buses[0]


@pytest.fixture(autouse=True)
def inbox_on_records(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    url = os.environ.get(URL_ENV)
    if not url:
        yield
        return
    import fakeredis

    from scripts.inbox.record_client import RoutedRedis, owned
    from scripts.inbox.records import Records

    bus, opened = _bus(url), fakeredis.FakeRedis
    stores: weakref.WeakKeyDictionary[Any, Records] = weakref.WeakKeyDictionary()
    buckets: list[str] = []
    plain: list[Any] = []

    def routed(*args: Any, server: Any = None, **kwargs: Any) -> RoutedRedis:
        server = server or fakeredis.FakeServer()
        if server not in stores:
            buckets.append(f"inbox-{os.getpid()}-{next(_numbers)}")
            stores[server] = Records(bus, buckets[-1])
            stores[server].provision()
        plain.append(opened(server=server, decode_responses=True))
        return RoutedRedis(opened(*args, server=server, **kwargs), stores[server])

    monkeypatch.setattr(fakeredis, "FakeRedis", routed)
    yield
    stray = {key for client in plain for key in _keys(client) if owned(key)}
    stored = 0
    for bucket in buckets:
        stored += bus._loop.run(bus._js.stream_info(f"KV_{bucket}")).state.last_seq
        bus._loop.run(bus._js.delete_stream(f"KV_{bucket}"))
    with Path(os.environ[STORED_ENV]).open("a") as log:
        log.write(f"{stored}\n")
    assert not stray


def _keys(client: Any) -> list[str]:
    client.connection_pool.connection_kwargs["server"].connected = True
    return [str(key) for key in client.keys("*")]
