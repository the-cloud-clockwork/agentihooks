"""A pytest plugin that runs a test file with the inbox keys of every fake Redis it opens in NATS records.

The records live at AGENTIHOOKS_TEST_RECORDS_URL; no inbox key may be left in a fake Redis when a test ends.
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


def _server(client: Any) -> Any:
    return client.connection_pool.connection_kwargs["server"]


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

    class Client(opened):
        def flushall(self, *args: Any, **kwargs: Any) -> Any:
            answer = super().flushall(*args, **kwargs)
            records = stores[_server(self)]
            for key in records.under():
                records.run(lambda step, key=key: step.drop(key))
            switched(self, records)
            return answer

    def fake(*args: Any, server: Any = None, **kwargs: Any) -> Any:
        server = server or fakeredis.FakeServer()
        if server not in stores:
            buckets.append(f"inbox-{os.getpid()}-{next(_numbers)}")
            stores[server] = Records(_bus(URL), buckets[-1])
            stores[server].provision()
            plain.append(opened(server=server, decode_responses=True))
            switched(plain[-1], stores[server])
        return Client(*args, server=server, **kwargs)

    if not URL:
        yield
        return
    both = record_client.RoutedPipeline._on_records

    def noted(pipe: Any) -> list[Any]:
        others = [call for call in pipe.calls if pipe._kind(call) == record_client.REST and call[0] != "ping"]
        if others or pipe.guard is not None:
            with Path(MIXED).open("a") as log:
                log.write(f"{'writes' if others else 'watches'} {_caller()}\n")
        return both(pipe)

    monkeypatch.setattr(fakeredis, "FakeRedis", fake)
    found = property(lambda client: record_client.RecordStore(stores[_server(client.base)]))
    monkeypatch.setattr(record_client.RoutedRedis, "store", found)
    monkeypatch.setattr(record_client.RoutedPipeline, "_on_records", noted)
    yield
    stored = 0
    for bucket in buckets:
        stored += _buses[0]._loop.run(_buses[0]._js.stream_info(f"KV_{bucket}")).state.last_seq
        _buses[0]._loop.run(_buses[0]._js.delete_stream(f"KV_{bucket}"))
    with Path(STORED).open("a") as log:
        log.write(f"{stored}\n")
    for client in plain:
        _server(client).connected = True
        assert not [key for key in client.keys("*") if record_client.owned(key)]
