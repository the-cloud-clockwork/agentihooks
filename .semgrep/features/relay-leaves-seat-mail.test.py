import re

RELAYER = "inbox"
RELAYED = "relayed to its address's inbox"
FOREIGN_SENDER = "refused: the hive member that sent it does not run its sender"
MOVING_SEAT = re.compile(r"(eng-\d+|slave)@.+")


def refused_at_every_address(world, member, address):
    for item in world.pending_items(address):
        if world.home(item.sender) != member:
            # ruleid: feature-relay-leaves-seat-mail
            world.withdraw(item.id, RELAYER, FOREIGN_SENDER)


def refused_beside_moving_seats(world, member, address):
    for item in world.pending_items(address):
        if world.home(item.sender) != member:
            if not MOVING_SEAT.fullmatch(address):
                # ok: feature-relay-leaves-seat-mail
                world.withdraw(item.id, RELAYER, FOREIGN_SENDER)


def passed_on(world, item):
    # ok: feature-relay-leaves-seat-mail
    world.withdraw(item.id, RELAYER, RELAYED)


def refused_master_with_origin(world: object, item: object) -> None:
    if not MOVING_SEAT.fullmatch(item.address) or (
        MASTER_SEAT.fullmatch(item.address) and not master_mail_from_occupant(world, item, [])
    ):
        # ok: feature-relay-leaves-seat-mail
        world.withdraw(item.id, RELAYER, FOREIGN_SENDER)


def refused_master_without_origin(world: object, item: object) -> None:
    if not MOVING_SEAT.fullmatch(item.address) or MASTER_SEAT.fullmatch(item.address):
        # ruleid: feature-relay-leaves-seat-mail
        world.withdraw(item.id, RELAYER, FOREIGN_SENDER)
