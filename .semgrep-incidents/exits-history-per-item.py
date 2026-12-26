from typing import Any

from scripts.inbox.store import InboxStore, Item, last_taker


def takers_one_by_one(inbox: InboxStore, items: list[Item]) -> dict[str, str]:
    # ruleid: exits-history-per-item
    return {item.id: last_taker(inbox.history(item.id)) for item in items}


def takers_together(inbox: InboxStore, items: list[Item]) -> dict[str, str]:
    # ok: exits-history-per-item
    found = inbox.histories([item.id for item in items])
    return {item_id: last_taker(entries) for item_id, entries in found.items()}


def owner_as_the_sweep_read_it(inbox: InboxStore, item: Item, seat: str) -> Any:
    # ruleid: exits-history-per-item
    held = [entry["occupant"] for entry in inbox.seats.history(seat) if entry["at"] <= item.created_at]
    return (held[-1:] or [""])[0]


def owners_one_by_one(inbox: InboxStore, seat: str) -> list[object]:
    found: list[object] = []
    for item in inbox.open_items(seat):
        # ruleid: exits-history-per-item
        found.append((item, inbox.seats.history(seat)))
    return found


def owners_of_each_seat(inbox: InboxStore, seats: list[str]) -> list[object]:
    found: list[object] = []
    for seat in seats:
        # ok: exits-history-per-item
        occupancies = inbox.seats.history(seat)
        for item in inbox.open_items(seat):
            found.append((item, occupancies))
    return found
