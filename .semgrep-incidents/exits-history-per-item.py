from scripts.inbox.store import InboxStore, Item, last_taker


def takers_one_by_one(inbox: InboxStore, items: list[Item]) -> dict[str, str]:
    # ruleid: exits-history-per-item
    return {item.id: last_taker(inbox.history(item.id)) for item in items}


def takers_together(inbox: InboxStore, items: list[Item]) -> dict[str, str]:
    # ok: exits-history-per-item
    found = inbox.histories([item.id for item in items])
    return {item_id: last_taker(entries) for item_id, entries in found.items()}


def owners_one_by_one(inbox: InboxStore, seats: list[str]) -> list[object]:
    found: list[object] = []
    for seat in seats:
        for item in inbox.open_items(seat):
            # ruleid: exits-history-per-item
            found.append((item, inbox.seats.history(seat)))
    return found


def owners_of_a_seat(inbox: InboxStore, seats: list[str]) -> list[object]:
    found: list[object] = []
    for seat in seats:
        # ok: exits-history-per-item
        occupancies = inbox.seats.history(seat)
        for item in inbox.open_items(seat):
            found.append((item, occupancies))
    return found
