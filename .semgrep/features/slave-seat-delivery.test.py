from typing import Any

from scripts.inbox.pool import _keeps_master_sender
from scripts.swarm_v2 import slave_seats


class Admission:
    def __init__(self, pool: Any) -> None:
        self.pool = pool

    def requested(self, sender: str, requested: str) -> Any:
        # ruleid: feature-slave-seat-delivery
        return self.pool.masters_for(sender, requested)

    def final(self, sender: str, address: str) -> Any:
        # ok: feature-slave-seat-delivery
        return self.pool.masters_for(sender, address)


def lost_provenance(redis: Any, sender: str, address: str) -> str:
    # ruleid: feature-slave-seat-delivery
    return slave_seats.reroute_item(redis, sender, address, scheduler_cron=False)


def kept_provenance(redis: Any, sender: str, address: str, ref: str) -> str:
    # ok: feature-slave-seat-delivery
    return slave_seats.reroute_item(redis, sender, address, scheduler_cron=False, ref=ref)


def unguarded_pool(pipe: Any, key: str, address: str) -> str:
    delivered = "master@sw"
    # ruleid: feature-slave-seat-delivery
    if address and pipe.hget(key, "occupant"):
        delivered = address
    return delivered


def escalation_only_pool(pipe: Any, key: str, address: str, item: Any) -> str:
    delivered = "master@sw"
    # ruleid: feature-slave-seat-delivery
    if address and pipe.hget(key, "occupant") and not item.ref.startswith("inbox-escalation:"):
        delivered = address
    return delivered


def guarded_pool(pipe: Any, key: str, address: str, item: Any) -> str:
    delivered = "master@sw"
    # ok: feature-slave-seat-delivery
    if (
        address
        and pipe.hget(key, "occupant")
        and not item.ref.startswith("inbox-escalation:")
        and not _keeps_master_sender(item.sender, scheduler_cron=item.scheduler_cron)
    ):
        delivered = address
    return delivered
