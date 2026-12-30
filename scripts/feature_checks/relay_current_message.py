from dataclasses import replace
from typing import Any, cast
from unittest.mock import MagicMock, patch

from scripts.swarm import naming


def reads_current() -> bool:
    from scripts.inbox import relay
    from scripts.inbox.store import Gone, Item

    seat = f"{naming.seat_label('eng', 1)}@{cast(Any, naming).space('agentihooks', '323133')}"
    listed = [
        Item(name, "sender", seat, "result", "pending", at, at)
        for at, name in enumerate(("done", "handed_off", "gone", "live"), 1)
    ]
    current = {
        item.id: replace(item, state=item.id) if item.id != "live" else item for item in listed if item.id != "gone"
    }
    hive, central = MagicMock(world="hive"), MagicMock(world="")

    def get(item_id: str) -> Item:
        if item_id not in current:
            raise Gone(item_id)
        return current[item_id]

    def home(address: str) -> str:
        return "hive" if address == "sender" else ""

    hive.get.side_effect = get
    hive.home.side_effect = home
    hive.history.return_value = []
    central.send.return_value = listed[-1]
    with patch.object(relay, "InboxStore", return_value=central):
        sent = [relay.relay_item(hive, item) for item in listed]
    return (
        sent == ["", "", "", "live"]
        and [call.args[0] for call in hive.get.call_args_list] == [item.id for item in listed]
        and [call.args[-1] for call in central.send.call_args_list] == ["live"]
        and [call.args[0] for call in hive.withdraw.call_args_list] == ["live"]
    )
