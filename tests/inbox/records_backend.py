"""A pytest plugin that runs a test file with every fake Redis it opens wrapped by the inbox's client.

With AGENTIHOOKS_TEST_RECORDS_URL the inbox keys live in NATS there, and none may be left in the fake Redis; without it
the client passes everything through to the fake Redis.
"""

import itertools
import os
import sys
import weakref
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

URL_ENV = "AGENTIHOOKS_TEST_RECORDS_URL"
STORED_ENV = "AGENTIHOOKS_TEST_RECORDS_STORED"
MIXED_ENV = "AGENTIHOOKS_TEST_RECORDS_MIXED"
URL, STORED, MIXED = (os.environ.get(name, "") for name in (URL_ENV, STORED_ENV, MIXED_ENV))
PLUMBING = ("record_client.py", "receipts.py", "records_backend.py")
_numbers = itertools.count()
_buses: list[Any] = []


def _bus(url: str) -> Any:
    from scripts.events.config import BusConfig
    from scripts.events.factory import open_bus

    if not _buses:
        _buses.append(open_bus(BusConfig(backend="nats", url=url)))
    return _buses[0]


def _caller() -> str:
    frame: Any = sys._getframe(1)
    while Path(frame.f_code.co_filename).name in PLUMBING:
        frame = frame.f_back
    return f"{Path(frame.f_code.co_filename).stem}.{frame.f_code.co_name}"


@pytest.fixture(autouse=True)
def inbox_client(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    import fakeredis

    from scripts.inbox import record_client
    from scripts.inbox.records import Records

    opened = fakeredis.FakeRedis
    stores: weakref.WeakKeyDictionary[Any, Records] = weakref.WeakKeyDictionary()
    buckets: list[str] = []
    plain: list[Any] = []

    def switched(base: Any, records: Records) -> None:
        records.run(lambda step: step.put(record_client.GATE, record_client.ON_RECORDS.encode()))
        base.set(record_client.SWITCH, record_client.ON_RECORDS)

    class Client(record_client.RoutedRedis):
        def flushall(self) -> None:
            self.base.flushall()
            if URL:
                records = self.store.records
                for key in records.under():
                    records.run(lambda step, key=key: step.drop(key))
                switched(self.base, records)

    def routed(*args: Any, server: Any = None, **kwargs: Any) -> Client:
        server = server or fakeredis.FakeServer()
        if URL and server not in stores:
            buckets.append(f"inbox-{os.getpid()}-{next(_numbers)}")
            stores[server] = Records(_bus(URL), buckets[-1])
            stores[server].provision()
            plain.append(opened(server=server, decode_responses=True))
            switched(plain[-1], stores[server])
        return Client(opened(*args, server=server, **kwargs), lambda: stores[server])

    both = record_client.RoutedPipeline._on_records

    def noted(pipe: Any) -> list[Any]:
        others = [call for call in pipe.calls if pipe._kind(call) == record_client.REST and call[0] != "ping"]
        if others or pipe.guard is not None:
            with Path(MIXED).open("a") as log:
                log.write(f"{'writes' if others else 'watches'} {_caller()}\n")
        return both(pipe)

    monkeypatch.setattr(fakeredis, "FakeRedis", routed)
    monkeypatch.setattr(record_client.RoutedPipeline, "_on_records", noted)
    yield
    stored = 0
    for bucket in buckets:
        stored += _buses[0]._loop.run(_buses[0]._js.stream_info(f"KV_{bucket}")).state.last_seq
        _buses[0]._loop.run(_buses[0]._js.delete_stream(f"KV_{bucket}"))
    if URL:
        with Path(STORED).open("a") as log:
            log.write(f"{stored}\n")
    for client in plain:
        client.connection_pool.connection_kwargs["server"].connected = True
        assert not [key for key in client.keys("*") if record_client.owned(key)]
