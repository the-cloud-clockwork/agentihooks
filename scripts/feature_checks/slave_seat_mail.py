"""Live check that a slave stop gives the open mail of its seat to the next slave, and withdraws it once the swarm has
stopped, asked of the installed exit code over an inbox that holds one message the slave took."""

from typing import Any
from unittest.mock import MagicMock, patch

SEAT = "slave@probe"
NAME = "slave@abcdef-0001"


def _settled(state: str, cron: bool = False) -> tuple[list[str], int]:
    """Where a swarm in ``state`` moved the message, or the ``cron`` notice, its stopped slave took, and how often it
    withdrew it."""
    from scripts.inbox import exits
    from scripts.inbox.store import Item
    from scripts.swarm import naming
    from scripts.swarm import store as swarm_store
    from scripts.swarm_v2 import masters

    item = Item("probe", "swarm", SEAT, "read the live figures", "delivered", 1, 1, scheduler_cron=cron)

    def open_items_of(addresses: list[str]) -> dict[str, list[Item]]:
        return {address: [item] if address == SEAT else [] for address in addresses}

    inbox: Any = MagicMock()
    inbox.worlds.return_value = [inbox]
    inbox.seats.known_seat.return_value = SEAT
    inbox.open_items_of.side_effect = open_items_of
    inbox.histories.return_value = {item.id: [{"by": NAME, "state": "delivered"}]}
    with (
        patch.object(naming, "NameRegistry") as names,
        patch.object(swarm_store, "RedisStore") as store,
        patch.object(masters, "MasterSeats") as seats,
    ):
        names.return_value.entry.return_value = {"type": "slave"}
        store.return_value.slugs.return_value = ["probe"]
        store.return_value.config.return_value.state = state
        seats.return_value.retired.return_value = []
        seats.return_value.count.return_value = 1
        exits.settle(inbox, NAME, "", "stopped")
    return [call.args[2] for call in inbox.redirect.call_args_list], inbox.withdraw.call_count


def kept() -> bool:
    """Whether a slave stop moves the message to the seat, and withdraws it only in a swarm that has stopped."""
    return _settled("running") == ([SEAT], 0) and _settled("stopped") == ([], 1)


def notices_end() -> bool:
    """Whether a slave stop ends the cron notice the slave took, while a message still moves to the seat."""
    return _settled("running", cron=True) == ([], 0) and _settled("running") == ([SEAT], 0)
