from typing import Any

from scripts.events.bus import StateStore
from scripts.scheduler.core import Scheduler


def pending(state: StateStore, payload: str, owner: str = "owner") -> tuple[dict[str, Any], str]:
    """A claimed schedule as its slot receives it, and the id of its one delivery."""
    scheduler = Scheduler(state, machine="proof")
    entry = scheduler.timer(owner=owner, payload=payload, delay=0, now=0)
    entry.start(now=0)
    scheduler.change(lambda document: Scheduler._claim(document, 0))
    row = scheduler.get(entry.id).record
    return {**row, "document": scheduler.key("entries").removesuffix(":entries")}, f"{row['pending']['id']}:slot"
