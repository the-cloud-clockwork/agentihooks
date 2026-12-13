from typing import Any

from scripts.inbox.pool import _keeps_master_sender


def sender_blind_pool(pipe: Any, key: str, address: str, item: Any) -> str:
    delivered = "master@sw"
    # ruleid: feature-slave-master-seat-loop
    if address and pipe.hget(key, "occupant") and not item.ref.startswith("inbox-escalation:"):
        delivered = address
    return delivered


def sender_aware_pool(pipe: Any, key: str, address: str, item: Any) -> str:
    delivered = "master@sw"
    # ok: feature-slave-master-seat-loop
    if (
        address
        and pipe.hget(key, "occupant")
        and not item.ref.startswith("inbox-escalation:")
        and not _keeps_master_sender(item.sender, scheduler_cron=item.scheduler_cron)
    ):
        delivered = address
    return delivered
