"""Live check that the installed exits sweep reads the open mail of the agents that left, and of their seats, in one call
per inbox, and still closes the open message of one of them."""

from typing import Any
from unittest.mock import MagicMock, patch


def _swept(gone: int) -> tuple[int, list[str]]:
    """How often a sweep over that many agents that left read open mail, and the messages it closed: the last agent has
    one, and every agent finished its task."""
    from scripts.inbox import exits
    from scripts.inbox.store import Item
    from scripts.swarm import naming

    seats = {f"eng-{n}@abcdef-000{n}": f"eng-{n}@probe" for n in range(1, gone + 1)}
    last = f"eng-{gone}@abcdef-000{gone}"

    def open_items_of(addresses: list[str]) -> dict[str, list[Item]]:
        item = Item("probe", "swarm", last, "probe", "pending", 1, 1)
        return {address: [item] if address == last else [] for address in addresses}

    def tasks() -> dict[str, dict[str, str]]:
        return {name: {"claimed_by": name, "state": "done"} for name in seats}

    sweeps: Any = exits
    inbox: Any = MagicMock()
    inbox.worlds.return_value = [inbox]
    inbox.sweep_notes.return_value = (set[str](), dict[str, str]())
    inbox.quiet.return_value = set[str]()
    inbox.open_items_of.side_effect = open_items_of
    inbox.seats.known_seat.side_effect = seats.get
    store: Any = MagicMock()
    store.agents.return_value = []
    store.seats.unsettled_seats.return_value = list(seats.items())
    store.seats.exits_page.return_value = None
    store.seats.exits.return_value = {name: {} for name in seats}
    store.seats.swept_seats.return_value = set[str]()
    with patch.object(naming, "NameRegistry") as names:
        names.return_value.entry.return_value = {"type": "engineer"}
        sweeps.sweep(inbox, "probe", store, tasks)
    read = inbox.open_items_of.call_count + inbox.open_items.call_count
    return read, [call.args[0] for call in inbox.withdraw.call_args_list]


def read_together() -> bool:
    return _swept(1) == _swept(8) == (1, ["probe"])
