from dataclasses import replace
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock, patch

from scripts.swarm import naming


def ended() -> bool:
    from scripts.events import memory
    from scripts.events.bus import Bus
    from scripts.events.config import BusConfig
    from scripts.events.envelope import Envelope
    from scripts.hub import inbox_wake
    from scripts.inbox.store import Item

    swarm = cast(Any, naming).space("agentihooks", "323133")
    seat = f"{naming.seat_label('eng', 1)}@{swarm}"
    items = {key: Item(key, "sender", seat, "request", "pending", 1, 1) for key in ("closed", "open")}
    inbox: Any = MagicMock()
    inbox.redis.smembers.return_value = set()
    inbox.worlds.return_value = [inbox]
    inbox.closed_names.return_value = [(key, seat) for key in items]
    inbox.get.side_effect = items.__getitem__
    bus = cast(Bus, memory.open_bus(BusConfig()))
    try:
        reactor: Any = inbox_wake.InboxWake(
            bus, store=SimpleNamespace(redis=inbox.redis), ledger=MagicMock(), herdr=MagicMock()
        )
        arrivals = [Envelope(key, "inbox.wake", swarm, "inbox-wake", key, 1, 1, "sender", {}) for key in items]
        with patch.object(inbox_wake, "InboxStore", return_value=inbox):
            for event in arrivals:
                reactor.handle(event)
            items["closed"] = replace(items["closed"], state="done")
            reactor.flush()
            reactor.handle(arrivals[0])
        return (
            reactor.state.get(reactor._key(swarm, "closed")) is None
            and reactor.state.get(reactor._key(swarm, "open")) is not None
        )
    finally:
        bus.close()
