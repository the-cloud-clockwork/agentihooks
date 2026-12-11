from scripts.swarm import seat_spawn
from scripts.swarm.store import SLAVE


def _bad_literal_lane(name: str) -> seat_spawn.Seat:
    # ruleid: feature-slave-seat-tick-lifecycle
    return seat_spawn.Seat("slave", name)


def good_constant_lane(name: str) -> seat_spawn.Seat:
    # ok: feature-slave-seat-tick-lifecycle
    return seat_spawn.Seat(SLAVE, name)
