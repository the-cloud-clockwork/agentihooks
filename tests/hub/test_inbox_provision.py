from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from scripts.inbox.bus import SeatInbox
from tests.hub.test_inbox_wake import rig as rig


@pytest.mark.feature("hub-seat-inbox-provision")
def test_a_readdressed_item_prepares_its_new_seat_before_retrying(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    prepared: list[str] = []
    original = SeatInbox.provision

    def provision(mail: SeatInbox, address: str) -> None:
        prepared.append(address)
        original(mail, address)

    monkeypatch.setattr(SeatInbox, "provision", provision)
    item = rig.inbox.send("sender", "eng-1@sw", "moved request")
    rig.reactor.flush()
    rig.inbox.redirect(item.id, "swarm", "eng-2@sw", "seat moved")
    rig.inbox.redis.sadd(rig.inbox.key("wake-outbox"), item.id)
    rig.reactor.flush()
    assert prepared == ["eng-1@sw", "eng-2@sw"]
    assert rig.inbox.redis.scard(rig.inbox.key("wake-outbox")) == 0


@pytest.mark.feature("hub-seat-inbox-provision")
def test_failed_consumer_preparation_publishes_nothing_and_keeps_the_retry(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    item = rig.inbox.send("sender", "eng-1@sw", "work")
    prepare = Mock(side_effect=RuntimeError("consumer unavailable"))
    monkeypatch.setattr(SeatInbox, "provision", prepare)
    with pytest.raises(RuntimeError, match="consumer unavailable"):
        rig.reactor.flush()
    assert rig.inbox.redis.sismember(rig.inbox.key("wake-outbox"), item.id)
    assert rig.reader.fetch(10, 0) == []
    prepare.assert_called_once_with("eng-1@sw")


@pytest.mark.feature("hub-seat-inbox-provision")
def test_direct_agent_mail_publishes_without_preparing_a_seat(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.swarm.naming import NameRegistry

    def slug_of(registry: NameRegistry, name: str) -> str:
        return "sw" if name == "worker" else ""

    monkeypatch.setattr(NameRegistry, "slug_of", slug_of)
    prepare = Mock(side_effect=AssertionError("direct agent mail has no seat consumer"))
    monkeypatch.setattr(SeatInbox, "provision", prepare)
    item = rig.inbox.send("sender", "worker", "direct work")
    rig.reactor.flush()
    [delivery] = rig.bus.events.consumer("direct-proof", "swarm.sw.inbox.*").fetch(10, 0)
    assert delivery.event.id == item.id
    assert rig.inbox.redis.scard(rig.inbox.key("wake-outbox")) == 0
    prepare.assert_not_called()
