from collections.abc import Callable, Iterator
from typing import Any

import pytest

from tests.events.nats_server import running


@pytest.fixture(scope="module")
def url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    with running(tmp_path_factory.mktemp("errors") / "nats") as found:
        yield found


@pytest.fixture(params=["memory", "nats"])
def store(request: pytest.FixtureRequest) -> Iterator[tuple[Any, Callable[[], None]]]:
    """A client of the store, in memory and on a NATS server, and what cuts it off."""
    if request.param == "memory":
        from tests.store_double import StoreDouble, StoreServer

        server = StoreServer()
        yield StoreDouble(server), lambda: setattr(server, "connected", False)
        return
    from scripts.events.config import BusConfig
    from scripts.events.factory import open_bus
    from scripts.inbox.record_client import GATE, ON_RECORDS, StoreClient
    from scripts.inbox.record_store import Answering

    bus = open_bus(BusConfig(backend="nats", url=request.getfixturevalue("url")))
    records = Answering(bus, f"swarm-{abs(hash(request.node.name))}")
    records.provision()
    records.run(lambda step: step.put(GATE, ON_RECORDS.encode()))
    yield StoreClient(lambda: records), bus.close
    bus.close()
