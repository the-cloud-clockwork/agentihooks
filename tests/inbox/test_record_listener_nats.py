from pathlib import Path

import pytest

from tests.events.nats_server import running


@pytest.mark.feature("swarm-record-store")
@pytest.mark.parametrize("side", ["redis", "records"])
def test_a_listener_in_a_with_statement_is_closed_at_its_end(tmp_path: Path, side: str) -> None:
    import fakeredis

    from scripts.events.config import BusConfig
    from scripts.events.factory import open_bus
    from scripts.inbox.record_client import GATE, StoreClient
    from scripts.inbox.record_store import Answering

    with running(tmp_path / "nats") as url:
        bus = open_bus(BusConfig(backend="nats", url=url))
        records = Answering(bus, "listener")
        records.provision()
        records.run(lambda step: step.put(GATE, side.encode()))
        client = StoreClient(fakeredis.FakeRedis(decode_responses=True), lambda: records)
        with client.pubsub() as listener:
            listener.subscribe("bell")
            assert listener.get_message(timeout=5)["type"] == "subscribe"
            client.publish("bell", "eng-1@sw")
            assert listener.get_message(timeout=5)["data"] == "eng-1@sw"
            assert listener.subscribed
        assert not listener.subscribed
        bus.close()
