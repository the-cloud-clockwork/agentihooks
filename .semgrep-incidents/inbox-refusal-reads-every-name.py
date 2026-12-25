from scripts.inbox.store import InboxStore


def listed_by_every_name(inbox: InboxStore, slug: str) -> set[str]:
    # ruleid: inbox-refusal-reads-every-name
    return {row["name"] for row in inbox.names.names(slug)}


def listed_by_seat_holders(inbox: InboxStore, slug: str) -> set[str]:
    seats = inbox.seats.swarm_seats(slug)
    # ok: inbox-refusal-reads-every-name
    return {row.occupant for row in inbox.seats.occupants(seats).values() if row.occupant}
