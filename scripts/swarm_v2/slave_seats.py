"""A slave seat launches cloned from its paired master: same account, profile and model, held to the master's own
front-door-versus-backend effort split.
"""

from scripts.swarm.store import SLAVE
from scripts.swarm_v2 import front_door


def launch_front(slug: str, lane: str, seat: str) -> bool:
    """Whether a master or its paired slave launches as the front door, for launch routing and effort only; never
    for page chat or operator authority, which stays with front_door.holds."""
    if lane == SLAVE:
        return seat.partition("@")[0] == SLAVE
    return front_door.holds(slug, seat)
