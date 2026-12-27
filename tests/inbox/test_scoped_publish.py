from dataclasses import replace
from typing import cast
from unittest.mock import Mock

import pytest

from scripts.events import memory
from scripts.events.bus import Bus
from scripts.events.config import BusConfig
from scripts.events.nats import NatsBus
from scripts.hive import nats_grant
from scripts.hive.nats_grant import Signer
from scripts.inbox import bus
from scripts.inbox.store import InboxStore
from tests.events.test_scoped_nats import hub as hub
from tests.events.test_scoped_nats import member
from tests.hive.test_nats_grant import signer as signer


@pytest.mark.feature("scoped-member-inbox-publish")
@pytest.mark.parametrize("fails", [False, True])
def test_scoped_member_send_selects_swarm_before_state_and_only_falls_back_on_failure(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], fails: bool
) -> None:
    from tests.store_double import StoreDouble

    monkeypatch.setenv("AGENTIHOOKS_BUS", "nats")
    monkeypatch.setenv("AGENTIHOOKS_BUS_SCOPED", "1")
    monkeypatch.setenv("AGENTIHOOKS_BUS_SWARMS", "swarm")
    monkeypatch.setenv("AGENTIHOOKS_HIVE_ID", "member")
    monkeypatch.setenv("AGENTIHOOKS_HIVE_REDIS_URL", "redis://member")
    monkeypatch.setenv("AGENTIHOOKS_DEPLOYMENT", "remote")
    monkeypatch.setattr(bus, "OPEN_WAIT_S", 30.0)
    shared = cast(Bus, memory.open_bus(BusConfig(scoped=True)))
    publisher = bus.SeatPublisher(lambda: shared)
    monkeypatch.setattr(bus, "_publisher", lambda config: publisher)
    own = shared.for_swarm("swarm")
    original_publish = own.events.publish
    publish = Mock(side_effect=OSError("bus unavailable") if fails else original_publish)
    monkeypatch.setattr(own.events, "publish", publish)
    store = InboxStore(StoreDouble())
    assert store.world == "member"
    try:
        item = store.send("alice", "eng-1@swarm", "work")
        assert store.get(item.id) == item
        if fails:
            assert "bus unavailable" in capsys.readouterr().err
            assert publisher._bus is None
        else:
            assert capsys.readouterr().err == ""
            assert publisher._bus is shared
            publish.assert_called()
            [receipt] = bus.SeatInbox(shared, "swarm").consumer("eng-1@swarm", "session").fetch(5, 0)
            assert receipt.event.id == item.id
            assert receipt.event.swarm == "swarm"
            assert receipt.event.data["text"] == "work"
    finally:
        shared.close()


@pytest.mark.feature("scoped-member-inbox-publish")
def test_scoped_nats_member_sends_without_root_state_or_redis_fallback(
    hub: Bus, signer: Signer, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from tests.store_double import StoreDouble

    monkeypatch.setenv("AGENTIHOOKS_BUS", "nats")
    monkeypatch.setenv("AGENTIHOOKS_BUS_SCOPED", "1")
    monkeypatch.setenv("AGENTIHOOKS_BUS_SWARMS", "rig")
    monkeypatch.setenv("AGENTIHOOKS_HIVE_ID", "m1")
    monkeypatch.setenv("AGENTIHOOKS_HIVE_REDIS_URL", "redis://member")
    monkeypatch.setenv("AGENTIHOOKS_DEPLOYMENT", "remote")
    monkeypatch.setattr(bus, "OPEN_WAIT_S", 30.0)
    address = "eng-1@rig"
    consumer = bus.SeatInbox(hub, "rig").consumer(address, "session")
    client = cast(Bus, member(signer))
    publisher = bus.SeatPublisher(lambda: client)
    monkeypatch.setattr(bus, "_publisher", lambda config: publisher)
    store = InboxStore(StoreDouble())
    assert store.world == "m1"
    try:
        item = store.send("alice", address, "work")
        assert capsys.readouterr().err == ""
        assert publisher._bus is client
        [receipt] = consumer.fetch(1, 1000)
        assert receipt.event.id == item.id
        assert receipt.event.swarm == "rig"
        assert receipt.event.data["text"] == "work"
        assert store.get(item.id) == item
    finally:
        client.close()


@pytest.mark.feature("scoped-member-inbox-publish")
@pytest.mark.parametrize("address", ["master@rig-doctor", "engineer@323133-0001"])
def test_mail_to_a_swarm_the_login_does_not_cover_asks_the_server_nothing(
    hub: Bus, signer: Signer, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], address: str
) -> None:
    from tests.store_double import StoreDouble

    login = nats_grant.mint(replace(signer, member_swarms={"m1": ("rig",)}), "m1")
    for name, value in {
        "AGENTIHOOKS_BUS": "nats",
        "AGENTIHOOKS_BUS_SCOPED": "1",
        "AGENTIHOOKS_BUS_SWARMS": "rig",
        "AGENTIHOOKS_BUS_CREDENTIALS": login,
        "AGENTIHOOKS_BUS_URL": signer.url,
        "AGENTIHOOKS_BUS_BIND": "1",
        "AGENTIHOOKS_HIVE_ID": "m1",
        "AGENTIHOOKS_HIVE_REDIS_URL": "redis://member",
        "AGENTIHOOKS_DEPLOYMENT": "remote",
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(bus, "OPEN_WAIT_S", 30.0)
    consumer = bus.SeatInbox(hub, "rig").consumer("eng-1@rig", "session")
    publisher = bus._publisher(BusConfig.from_environ())
    store = InboxStore(StoreDouble())
    monkeypatch.setattr(store.names, "slug_of", lambda name: "rig-doctor")
    try:
        foreign = store.send("alice", address, "work")
        own = store.send("alice", "eng-1@rig", "work")
        assert capsys.readouterr().err == ""
        client = publisher._bus
        assert isinstance(client, NatsBus)
        assert client.refused() == ""
        assert store.redis.smembers(store.key("wake-outbox")) == {foreign.id, own.id}
        [receipt] = consumer.fetch(5, 1000)
        assert receipt.event.id == own.id
    finally:
        bus._drop(publisher._bus)
        bus._publisher.cache_clear()
