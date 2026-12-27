from typing import TYPE_CHECKING

from scripts.ci_lab.delivery import CLASSES
from scripts.ci_lab.queue import DEFAULT

if TYPE_CHECKING:
    from scripts.ci_lab.scheduler import Scheduler


class Slots:
    def __init__(self, scheduler: "Scheduler", now_ms: int) -> None:
        self.scheduler = scheduler
        self.now_ms = now_ms
        self.free: int | None = None

    def allows(self, tier: int) -> bool:
        if CLASSES[tier] != "backfill":
            return True
        if self.free is None:
            load = self.scheduler.load(self.now_ms, prune_offers=False)
            self.free = load.slots_free - sum(load.pending_slots.values())
        return self.free >= DEFAULT.slots

    def take(self) -> None:
        if self.free is not None:
            self.free -= DEFAULT.slots
