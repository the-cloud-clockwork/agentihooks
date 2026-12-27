from typing import Any

from scripts.events import nats_batch
from scripts.events.bus import Bus, StateConflict, StateEntry
from scripts.events.nats import NatsBus

BUCKET = "inbox-wake"
STREAM = f"KV_{BUCKET}"
PREFIX = f"$KV.{BUCKET}."


class WakeRecords:
    def __init__(self, bus: Bus) -> None:
        self.native: Any = bus if isinstance(bus, NatsBus) else None
        self.state = bus.state(BUCKET)
        self._after = 1

    def forget(self, key: str, revision: int) -> bool:
        entry = self.state.get(key)
        if entry is None:
            return True
        if entry.revision != revision:
            raise StateConflict(f"wake record {key!r} changed")
        if self.native is not None:
            self.native._loop.run(self.native._js.purge_stream(STREAM, subject=f"{PREFIX}{key}", seq=revision + 1))
        else:
            self.state.delete(key, revision)
        return self.state.get(key) is None

    def page(self, limit: int) -> list[StateEntry]:
        if self.native is None:
            return []
        rows, after = self.native._loop.run(
            nats_batch.page_from(self.native._js, STREAM, f"{PREFIX}>", self._after, limit)
        )
        self._after = after or 1
        entries = []
        for subject in rows:
            if entry := self.state.get(subject.removeprefix(PREFIX)):
                entries.append(entry)
        return entries
