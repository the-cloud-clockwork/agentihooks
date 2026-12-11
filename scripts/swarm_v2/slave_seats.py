"""A slave seat launches cloned from its paired master: same account, profile and model, held to the master's own
front-door-versus-backend effort split.
"""

from typing import Any

from scripts.inbox.seats import SeatRegistry, seat_address  # pyright: ignore[reportUnknownVariableType]
from scripts.swarm.store import MASTER, SLAVE
from scripts.swarm_v2 import front_door


def launch_front(slug: str, lane: str, seat: str) -> bool:
    """Whether a master or its paired slave launches as the front door, for launch routing and effort only; never
    for page chat or operator authority, which stays with front_door.holds."""
    if lane == SLAVE:
        return seat.partition("@")[0] == SLAVE
    return front_door.holds(slug, seat)


def slave_of(master_seat: str) -> str:
    """The bare slave seat label pairing with a bare master seat label, '' off a master seat."""
    if master_seat == MASTER:
        return SLAVE
    if master_seat.startswith(f"{MASTER}-"):
        return f"{SLAVE}{master_seat.removeprefix(MASTER)}"
    return ""


def _is_bare(bare: str, lane: str) -> bool:
    return bare == lane or bare.startswith(f"{lane}-")


def reroute_item(redis: Any, sender: str, address: str) -> str:
    """The slave seat an inbox item for a master seat reaches instead of its master, while that slave has a live
    occupant and sender is neither the operator, a master seat or agent, nor the master's own slave; address
    otherwise, which keeps every item with no live paired slave reaching the master exactly as it does today."""
    bare, at, slug = address.partition("@")
    if not at or not _is_bare(bare, MASTER):
        return address
    if sender == "operator":
        return address
    sender_bare = sender.partition("@")[0]
    if _is_bare(sender_bare, MASTER) or _is_bare(sender_bare, SLAVE):
        return address
    slave_bare = slave_of(bare)
    occupant = SeatRegistry(redis).occupant(seat_address(slug, slave_bare)).occupant  # pyright: ignore[reportUnknownMemberType]
    return seat_address(slug, slave_bare) if occupant else address


def slave_seat_address(slug: str, master_address: str) -> str:
    """The slave seat address pairing with a master seat address, '' off a master seat address."""
    bare = slave_of(master_address.partition("@")[0])
    return seat_address(slug, bare) if bare else ""
