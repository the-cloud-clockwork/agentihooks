from typing import Any

from scripts.inbox.seats import SeatRegistry, seat_address
from scripts.swarm.store import RedisStore
from scripts.swarm_v2.slave_seats import MASTER, SLAVE


def _bad_master_check(sender: str) -> bool:
    # ruleid: feature-slave-inbox-reroute
    return sender.startswith("master")


def _bad_slave_check(sender: str) -> bool:
    # ruleid: feature-slave-inbox-reroute
    return sender.startswith("slave")


def _is_bare(bare: str, lane: str) -> bool:
    # ok: feature-slave-inbox-reroute
    return bare == lane or bare.startswith(f"{lane}-")


def _bad_occupant_only_reroute(redis: Any, slug: str, slave_bare: str, address: str) -> str:
    occupant = SeatRegistry(redis).occupant(seat_address(slug, slave_bare)).occupant
    # ruleid: feature-slave-inbox-reroute
    return seat_address(slug, slave_bare) if occupant else address


def _live_occupant_reroute(redis: Any, slug: str, slave_bare: str, address: str) -> str:
    occupant = SeatRegistry(redis).occupant(seat_address(slug, slave_bare)).occupant
    live = any(
        agent.name == occupant and agent.state not in ("finished", "ended") for agent in RedisStore(redis).agents(slug)
    )
    # ok: feature-slave-inbox-reroute
    return seat_address(slug, slave_bare) if live else address


def _bad_master_cron_exclusion(sender_bare: str, address: str) -> str:
    # ruleid: feature-slave-inbox-reroute
    if _is_bare(sender_bare, MASTER) or _is_bare(sender_bare, SLAVE):
        return address
    return "slave@sw"


def _cron_master_exclusion(sender_bare: str, address: str, scheduler_cron: bool) -> str:
    # ok: feature-slave-inbox-reroute
    if (_is_bare(sender_bare, MASTER) and not scheduler_cron) or _is_bare(sender_bare, SLAVE):
        return address
    return "slave@sw"
