from typing import Any

from scripts.inbox.seats import SeatRegistry
from scripts.inbox.store import InboxStore


def _rerouted_store(redis: Any) -> InboxStore:
    # ruleid: feature-masters-channel-notice-skips-slave
    return InboxStore(redis)


def _rerouted_pair(redis: Any) -> tuple[SeatRegistry, InboxStore]:
    # ruleid: feature-masters-channel-notice-skips-slave
    registry, inbox = SeatRegistry(redis), InboxStore(redis)
    return registry, inbox


def _switched_off(redis: Any) -> InboxStore:
    # ruleid: feature-masters-channel-notice-skips-slave
    return InboxStore(redis, keep_seat=False)


def _seat_keeping_pair(redis: Any) -> tuple[SeatRegistry, InboxStore]:
    # ok: feature-masters-channel-notice-skips-slave
    registry, inbox = SeatRegistry(redis), InboxStore(redis, keep_seat=True)
    return registry, inbox
