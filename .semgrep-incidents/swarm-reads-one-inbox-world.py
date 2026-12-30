from typing import Any

from scripts.inbox import store as inbox_store
from scripts.inbox.store import CLOSED, InboxStore, Item


def answered(inbox: InboxStore, item_id: str) -> bool:
    # ruleid: swarm-reads-one-inbox-world
    return inbox.get(item_id).state in CLOSED


def backstops(redis: Any, name: str, seat: str) -> list[Item]:
    inbox = InboxStore(redis)
    # ruleid: swarm-reads-one-inbox-world
    return inbox.open_items(name) + inbox.open_items(seat)


def leaving(redis: Any, name: str) -> bool:
    # ruleid: swarm-reads-one-inbox-world
    return bool(inbox_store.InboxStore(redis).open_mail(name))


def notices(mail: Any, address: str) -> list[Item]:
    # ruleid: swarm-reads-one-inbox-world
    return mail.inbox.inbox(address)


def waiting(redis: Any, seats: list[str]) -> list[Item]:
    tick_inbox = InboxStore(redis)
    # ruleid: swarm-reads-one-inbox-world
    return [item for seat in seats for item in tick_inbox.pending_items(seat)]


def renamed(redis: Any, seat: str) -> list[Item]:
    mail = InboxStore(redis)
    # ruleid: swarm-reads-one-inbox-world
    return mail.open_items(seat)


def answered_anywhere(inbox: InboxStore, item_id: str) -> bool:
    # ok: swarm-reads-one-inbox-world
    return inbox.receiving(item_id).state in CLOSED


def found_anywhere(inbox: InboxStore, item_id: str) -> Item | None:
    # ok: swarm-reads-one-inbox-world
    return inbox.find(item_id, "pass")


def waiting_anywhere(redis: Any, seat: str) -> list[Item]:
    # ok: swarm-reads-one-inbox-world
    return [item for world in InboxStore(redis).worlds() for item in world.open_items(seat)]


def seats_anywhere(redis: Any, seat: str) -> list[Item]:
    found = list[Item]()
    for inbox in InboxStore(redis).worlds():
        # ok: swarm-reads-one-inbox-world
        found += inbox.open_items(seat)
    return found


def named_world(redis: Any, request: dict[str, str]) -> Item:
    inbox = InboxStore(redis, world=request["world"])
    # ok: swarm-reads-one-inbox-world
    return inbox.get(request["item"])


def key_read(inbox: InboxStore, key: str) -> str | None:
    # ok: swarm-reads-one-inbox-world
    return inbox.redis.get(key)


def close_default(redis: Any, item_id: str) -> None:
    inbox = InboxStore(redis)
    # ruleid: swarm-reads-one-inbox-world
    inbox.close(item_id, "swarm", "done")


def settle_default(mail: Any, item_id: str) -> None:
    # ruleid: swarm-reads-one-inbox-world
    mail.inbox.settle(item_id, "swarm", "done")


def redirect_default(redis: Any, item_id: str, seat: str) -> None:
    messages = InboxStore(redis)
    # ruleid: swarm-reads-one-inbox-world
    messages.redirect(item_id, "swarm", seat, "retired")


def withdraw_default(inbox: InboxStore, item_id: str) -> None:
    # ruleid: swarm-reads-one-inbox-world
    inbox.withdraw(item_id, "swarm", "retired")


def move_default(redis: Any, item_id: str, target: InboxStore) -> None:
    # ruleid: swarm-reads-one-inbox-world
    inbox_store.InboxStore(redis).move_world(item_id, target, "swarm", "retired")


def settle_every_world(inbox: InboxStore, item_id: str) -> None:
    # ok: swarm-reads-one-inbox-world
    inbox.settle_everywhere(item_id, "swarm", "done")
    for inbox in inbox.worlds():
        # ok: swarm-reads-one-inbox-world
        inbox.close(item_id, "swarm", "done")
        # ok: swarm-reads-one-inbox-world
        inbox.settle(item_id, "swarm", "done")
        # ok: swarm-reads-one-inbox-world
        inbox.withdraw(item_id, "swarm", "retired")


def move_listed(redis: Any, seat: str, target: InboxStore) -> None:
    for inbox in InboxStore(redis).worlds():
        for item in inbox.open_items(seat):
            # ok: swarm-reads-one-inbox-world
            inbox.redirect(item.id, "swarm", "master", "retired")
            # ok: swarm-reads-one-inbox-world
            inbox.move_world(item.id, target, "swarm", "retired")


def close_recorded_world(redis: Any, request: dict[str, str]) -> None:
    inbox = InboxStore(redis, world=request.get("world"))
    # ok: swarm-reads-one-inbox-world
    inbox.close(request["item"], "swarm", "done")


def close_listed(held: InboxStore, item: Item) -> None:
    # ok: swarm-reads-one-inbox-world
    held.close(item.id, "operator", "done")
    # ok: swarm-reads-one-inbox-world
    held.settle(item.id, "operator", "cancel", "refused")


def renamed_default_close(redis: Any, item_id: str) -> None:
    held = InboxStore(redis)
    # ruleid: swarm-reads-one-inbox-world
    held.close(item_id, "swarm", "done")
