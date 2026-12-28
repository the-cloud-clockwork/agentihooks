from typing import Any, cast
from unittest.mock import MagicMock, patch

from scripts.swarm import naming


def goes_on() -> bool:
    """One of three listed messages is gone at its withdraw: the relay sends each one centrally once and ends."""
    from scripts.hive import scope
    from scripts.inbox import relay
    from scripts.inbox.store import Gone, Item

    seat = f"{naming.seat_label('eng', 1)}@{cast(Any, naming).space('agentihooks', '323133')}"
    listed = [Item(name, "sender", seat, "result", "pending", at, at) for at, name in enumerate(("a", "b", "c"), 1)]
    ids = [item.id for item in listed]
    central, hive, redis = MagicMock(world=""), MagicMock(world="hive"), MagicMock()
    withdrawn: list[str] = []

    def home(address: str) -> str:
        return "hive" if address == "sender" else ""

    def withdraw(item_id: str, *reason: str) -> None:
        withdrawn.append(item_id)
        if item_id == "b":
            raise Gone(item_id)

    def store(client: Any, world: str = "") -> MagicMock:
        return hive if world else central

    redis.smembers.return_value = {seat}
    hive.redis = redis
    hive.home.side_effect = home
    hive.history.return_value = []
    hive.pending_items.return_value = listed
    hive.withdraw.side_effect = withdraw
    with patch.object(relay, "InboxStore", store), patch.object(scope, "members", return_value=["hive"]):
        try:
            sent = relay.relay(redis)
        except Gone:
            return False
    return sent == withdrawn == [call.args[-1] for call in central.send.call_args_list] == ids
