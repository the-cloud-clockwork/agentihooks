"""A learned note's age in whole days from its stored `at`, and the mark for a note overdue a fresh check."""

import time
from typing import Any

DAY_MS = 86_400_000
FRESH_DAYS = 14
STALE = ", check before acting"


def now_ms() -> int:
    """The wall clock in epoch milliseconds."""
    return int(time.time() * 1000)


def age(note: dict[str, Any], now: int) -> str:
    """The note's age as "<n> days old", empty when it carries no integer `at`, marked with STALE past FRESH_DAYS."""
    at = note.get("at")
    if not isinstance(at, int):
        return ""
    elapsed = max(0, now - at)
    days = elapsed // DAY_MS
    text = f"{days} day old" if days == 1 else f"{days} days old"
    return text + STALE if elapsed > FRESH_DAYS * DAY_MS else text


def label(note: dict[str, Any], now: int) -> str:
    """The note's maturity with its age appended, or the bare maturity when the note carries no `at`."""
    aged = age(note, now)
    return f"{note['maturity']}, {aged}" if aged else note["maturity"]
