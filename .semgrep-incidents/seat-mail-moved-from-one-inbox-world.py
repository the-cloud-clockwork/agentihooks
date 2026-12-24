from typing import Any

from scripts.inbox.store import CLOSED, InboxStore


def retire_slave(redis: Any, seat: str, front: str) -> None:
    inbox = InboxStore(redis)
    for item in inbox.inbox(seat):
        if item.state not in CLOSED:
            # ruleid: seat-mail-moved-from-one-inbox-world
            inbox.redirect(item.id, "swarm", front, "retired")


def retire_master(redis: Any, seat: str, front: str, ask: str) -> None:
    inbox, reason = InboxStore(redis), "retired"
    for item in inbox.open_items(seat):
        if item.id == ask:
            inbox.withdraw(item.id, "swarm", reason)
        else:
            # ruleid: seat-mail-moved-from-one-inbox-world
            inbox.redirect(item.id, "swarm", front, reason, expected_address=seat)


def retire_stuck(redis: Any, seats: list[str], target: InboxStore) -> None:
    inbox = InboxStore(redis)
    for seat in seats:
        for item in inbox.pending_items(seat):
            # ruleid: seat-mail-moved-from-one-inbox-world
            inbox.move_world(item.id, target, "swarm", "retired")


def retire_everywhere(redis: Any, seat: str, front: str) -> None:
    for inbox in InboxStore(redis).worlds():
        for item in inbox.inbox(seat):
            if item.state not in CLOSED:
                # ok: seat-mail-moved-from-one-inbox-world
                inbox.redirect(item.id, "swarm", front, "retired", expected_address=seat)


def retire_seats_everywhere(redis: Any, seats: list[str], front: str) -> None:
    worlds = InboxStore(redis).worlds()
    for seat in seats:
        for world in worlds:
            for item in world.open_items(seat):
                # ok: seat-mail-moved-from-one-inbox-world
                world.redirect(item.id, "swarm", front, "retired", expected_address=seat)


def pass_on(inbox: InboxStore, item_id: str, front: str) -> None:
    # ok: seat-mail-moved-from-one-inbox-world
    inbox.redirect(item_id, "operator", front, "passed on")
