"""Live check that a slave that stops passes on what agents asked and the newest item of each cron and ends the pile of
notices, asked of the installed exit and cron code over a mailbox held in memory, filled as the one of 24 December."""

from dataclasses import replace
from typing import Any
from unittest.mock import MagicMock, patch

SEAT = "slave@probe"
NAME = "slave@abcdef-0001"
ASKED = ("engineer@abcdef-0002", "ci@abcdef-0003", "master@abcdef-0004")
NOTICES = ("swarm", "ledger", "tick@probe", "dispatcher@abcdef-0005")
CRONS = ("Progress email due check", "Resource check", "Task completion check")
PILE = 100


def _mailbox() -> dict[str, Any]:
    """Every open item of the seat by id: three asks, and a pile of each kind of notice and of each cron."""
    from scripts.inbox.store import Item

    rows = [(sender, "May I?", False) for sender in ASKED]
    rows += [(sender, f"count {n}", False) for sender in NOTICES for n in range(PILE)]
    rows += [("seat crons", text, True) for text in CRONS for _ in range(PILE)]
    return {
        str(at): Item(str(at), sender, SEAT, text, "confirmed", at, at, scheduler_cron=cron)
        for at, (sender, text, cron) in enumerate(rows, 1)
    }


def _inbox(held: dict[str, Any]) -> Any:
    """An inbox of one world whose items live in ``held``; an item closed or withdrawn leaves it."""

    def open_items(address: str) -> list[Any]:
        return [item for item in held.values() if item.address == address]

    def closed(item_id: str, *_how: str) -> Any:
        return held.pop(item_id, None)

    def redirect(item_id: str, _by: str, address: str, *_how: str) -> Any:
        held[item_id] = replace(held[item_id], address=address, state="pending")
        return held[item_id]

    def history(_item_id: str) -> list[dict[str, str]]:
        return [{"by": NAME, "state": "delivered"}]

    def find(item_id: str, _by: str) -> Any:
        return held.get(item_id)

    inbox: Any = MagicMock()
    inbox.worlds.return_value = [inbox]
    inbox.seats.known_seat.return_value = SEAT
    inbox.seats.occupant.return_value.occupant = NAME
    inbox.open_items.side_effect = open_items
    inbox.settle.side_effect = closed
    inbox.withdraw.side_effect = closed
    inbox.redirect.side_effect = redirect
    inbox.history.side_effect = history
    inbox.find.side_effect = find
    return inbox


def ended() -> bool:
    """Whether the next slave finds the three asks and one item a cron waiting, and a cron's next item replaces its
    last one."""
    from scripts.inbox import exits, notices
    from scripts.swarm import naming
    from scripts.swarm import store as swarm_store
    from scripts.swarm_v2 import masters

    held = _mailbox()
    inbox, last = _inbox(held), len(held)
    with (
        patch.object(naming, "NameRegistry") as names,
        patch.object(swarm_store, "RedisStore") as store,
        patch.object(masters, "MasterSeats") as seats,
    ):
        names.return_value.entry.return_value = {"type": "slave"}
        store.return_value.slugs.return_value = ["probe"]
        store.return_value.config.return_value.state = "running"
        seats.return_value.retired.return_value = []
        seats.return_value.count.return_value = 1
        exits.settle(inbox, NAME, "", "stopped")
    newest = [str(last - PILE * n) for n in range(len(CRONS))]
    passed = {item_id for item_id, item in held.items() if item.state == "pending"}
    if set(held) != passed or passed != {"1", "2", "3", *newest}:
        return False
    fresh = replace(held[newest[0]], id="fresh", created_at=last + 1)
    held["fresh"] = fresh
    notices.replace_older(inbox, fresh)
    return set(held) == {"1", "2", "3", "fresh", *newest[1:]}
