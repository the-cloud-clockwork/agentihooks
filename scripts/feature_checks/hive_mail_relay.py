from dataclasses import replace
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock, call, patch

from scripts.swarm import naming


def immediate() -> bool:
    from scripts.events.bus import Bus
    from scripts.events.config import BusConfig
    from scripts.events.envelope import Envelope
    from scripts.events.memory import open_bus
    from scripts.hub import inbox_wake
    from scripts.inbox import relay
    from scripts.inbox.store import DuplicateItem, Gone, Item

    swarm = cast(Any, naming).space("agentihooks", "323133")
    seat = f"{naming.seat_label('eng', 1)}@{swarm}"
    origin = Item("mail-check", "sender", seat, "result", "pending", 1, 1, ref="note", fyi=True, task="task")
    central, hive, redis = MagicMock(world=""), MagicMock(world="hive"), MagicMock()
    placed: list[Item] = []
    for inbox, key in ((central, "central-item"), (hive, "hive-item")):
        inbox.redis = redis
        inbox.key.return_value = key
    central.worlds.return_value = [central, hive]
    hive.get.return_value = origin

    def home(address: str) -> str:
        return "hive" if address == "sender" else ""

    def exists(key: str) -> bool:
        return key == "hive-item" or bool(placed)

    hive.home.side_effect = home
    hive.history.return_value = []
    redis.exists.side_effect = exists

    def get(item_id: str) -> Item:
        if not placed:
            raise Gone(item_id)
        return placed[0]

    def send(sender: str, address: str, text: str, ref: str, fyi: bool, task: str, item_id: str) -> Item:
        if placed:
            raise DuplicateItem(item_id)
        placed.append(
            replace(origin, id=item_id, sender=sender, address=address, text=text, ref=ref, fyi=fyi, task=task)
        )
        return placed[0]

    central.get.side_effect, central.send.side_effect = get, send
    bus = cast(Bus, open_bus(BusConfig()))
    try:
        reactor = inbox_wake.InboxWake(bus, store=SimpleNamespace(redis=redis), ledger=MagicMock(), herdr=MagicMock())
        event = Envelope("wake-mail-check", "inbox.wake", swarm, "inbox-wake", origin.id, 1, 1, "sender", {})
        with (
            patch.object(inbox_wake, "InboxStore", return_value=central),
            patch.object(relay, "InboxStore", return_value=central),
        ):
            reactor.handle(event)
            reactor.handle(event)
        return (
            placed == [origin]
            and central.send.call_count == 1
            and hive.withdraw.call_args_list == [call(origin.id, relay.RELAYER, relay.RELAYED)]
        )
    finally:
        bus.close()
