import threading
from typing import Any

LEDGERS_KEPT = 4
ABSENT: Any = object()


class KeptParts:
    """Holds each part a repository read gave and reads it again only after a write touched it."""

    def __init__(self, repository: Any) -> None:
        self.repository, self.lock = repository, threading.Lock()
        self.held: dict[str, tuple[int, Any]] = {}

    def read(self, slug: str, *keys: str) -> dict[str, Any]:
        with self.lock:
            oldest = min((self.held[key][0] for key in keys if key in self.held), default=0)
            generation, touched = self.repository.touched_parts(slug, oldest)
            stale = [key for key in keys if key not in self.held or touched is None or key in touched]
            found: dict[str, Any] = self.repository.read(slug, *stale) if stale else {}
            for key in keys:
                self.held[key] = generation, part(found, key) if key in stale else self.held[key][1]
            return joined({key: self.held[key][1] for key in keys})


def part(found: dict[str, Any], key: str) -> Any:
    name, _, item = key.partition(".")
    value = found.get(name, ABSENT)
    return value.get(item, ABSENT) if item and value is not ABSENT else value


def joined(parts: dict[str, Any]) -> dict[str, Any]:
    whole: dict[str, Any] = {}
    for key, value in parts.items():
        name, _, item = key.partition(".")
        place = whole.setdefault(name, {}) if item else whole
        if value is not ABSENT:
            place[item or name] = value
    return whole


HELD: dict[str, KeptParts] = {}
GUARD = threading.Lock()


def read(repository: Any, slug: str, *keys: str) -> dict[str, Any]:
    with GUARD:
        held = HELD.pop(slug, None)
        if held is None or held.repository is not repository:
            held = KeptParts(repository)
        HELD[slug] = held
        while len(HELD) > LEDGERS_KEPT:
            HELD.pop(next(iter(HELD)))
    return held.read(slug, *keys)
