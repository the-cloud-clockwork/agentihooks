"""Which of two hubs runs the reactors: the one on the clearly busier machine, so the hub on the calmer one is free of
loops and answers the claims."""

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from scripts.events.bus import StateConflict
from scripts.hub import lease

NAME = "loops"
PRESSURE = Path("/proc/pressure/cpu")
CLEARLY = 0.15


def pressure() -> float | None:
    """The share of the last five minutes in which a task of this machine waited for a processor, or None where the
    system does not tell."""
    try:
        words = PRESSURE.read_text().splitlines()[0].split()
        return float(dict(word.split("=") for word in words[1:])["avg300"]) / 100
    except (OSError, IndexError, KeyError, ValueError):
        return None


def _busier(one: float | None, other: float | None) -> bool:
    return one is not None and other is not None and one - other >= CLEARLY


class LoopHome:
    """This hub's word in the record NAME, which one hub keeps with the load of its machine until a hub on a clearly
    busier machine takes it over or it runs out."""

    def __init__(
        self,
        bus: Any,
        holder: str,
        ttl_ms: int,
        clock: lease.Clock = lease.wall_ms,
        load: Callable[[], float | None] | None = None,
    ) -> None:
        self._store = bus.state(lease.BUCKET)
        self._holder, self._ttl_ms, self._clock = holder, ttl_ms, clock
        self._load = load or pressure
        self._other, self._until_ms = "", 0

    def settle(self) -> None:
        load, now = self._load(), self._clock()
        entry = self._store.get(NAME)
        if entry is not None:
            found = json.loads(entry.value)
            if found["holder"] != self._holder and found["expires_ms"] > now and not _busier(load, found["load"]):
                self._other = found["holder"]
                self._until_ms = found["expires_ms"] if _busier(found["load"], load) else 0
                return
        self._until_ms = 0
        told = json.dumps({"holder": self._holder, "expires_ms": now + self._ttl_ms, "load": load}).encode()
        try:
            if entry is None:
                self._store.create(NAME, told)
            else:
                self._store.update(NAME, told, entry.revision)
        except StateConflict:
            return

    def elsewhere(self) -> str:
        """The live hub on a clearly busier machine, where the loops belong, or nothing when they may stay here."""
        return self._other if self._until_ms > self._clock() else ""
