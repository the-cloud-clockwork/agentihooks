"""Mail a hive member sends to an address outside its own keys waits there, because the member's Redis user writes only
below its own hive key; the controller moves each such item to its address's inbox and refuses one whose sender that
member does not run, save at a seat whose mail the exits sweep moves to its next occupant. The history
of an item a stand in got for the front door pair goes on naming the seat it was written to."""

from contextlib import suppress
from typing import Any

from scripts.hive import scope
from scripts.inbox.exits import FOREIGN_SENDER, MASTER_SEAT, MOVING_SEAT, refuse_master_mail
from scripts.inbox.store import CLOSED, MOVE_ATTEMPTS, DuplicateItem, Gone, InboxStore, Item, Moved

RELAYER = "inbox"
RELAYED = "relayed to its address's inbox"


def _refuse_foreign(world: InboxStore, item: Item) -> None:
    with suppress(Gone):
        if not MOVING_SEAT.fullmatch(item.address):
            world.withdraw(item.id, RELAYER, FOREIGN_SENDER)
        elif MASTER_SEAT.fullmatch(item.address):
            history = world.seats.histories([item.address])[item.address]
            refuse_master_mail(world, item, history, RELAYER)


def relay_item(world: InboxStore, item: Item) -> str:
    from scripts.swarm.store_faults import Changed
    from scripts.swarm_v2 import stand_in

    if not world.world:
        return ""
    try:
        item = world.get(item.id)
    except Gone:
        return ""
    if item.state in CLOSED or world.home(item.address) == world.world:
        return ""
    if world.home(item.sender) != world.world:
        _refuse_foreign(world, item)
        return ""
    central = InboxStore(world.redis, world="")
    home = stand_in.origin(world.history(item.id), item.address.partition("@")[2])
    sent = ""
    for attempt in range(MOVE_ATTEMPTS):
        try:
            placed = central.send(item.sender, item.address, item.text, item.ref, item.fyi, item.task, item.id)
        except DuplicateItem:
            break
        except Changed:
            if attempt + 1 == MOVE_ATTEMPTS:
                raise
        else:
            if home:
                reason = stand_in.STANDS_IN.format(acting=placed.address, seat=home)
                central.home_store(placed.address).note(item.id, "relayed", RELAYER, reason, placed.created_at)
            sent = item.id
            break
    _end_copy(world, item.id)
    return sent


def _end_copy(world: InboxStore, item_id: str) -> None:
    """Every message that leaves the same address in between costs one of the tries of a withdrawal, and the hub relays
    a burst side by side, so a withdrawal that ran out of tries is taken up again."""
    for attempt in range(MOVE_ATTEMPTS):
        try:
            world.withdraw(item_id, RELAYER, RELAYED)
        except Gone:
            return
        except Moved:
            if attempt + 1 == MOVE_ATTEMPTS:
                raise
        else:
            return


def relay(redis: Any) -> list[str]:
    sent = []
    for member in scope.members(redis):
        world = InboxStore(redis, world=member)
        for address in sorted(redis.smembers(world.key("waiting"))):
            if world.home(address) == member:
                continue
            for item in world.pending_items(address):
                if item_id := relay_item(world, item):
                    sent.append(item_id)
    return sent
