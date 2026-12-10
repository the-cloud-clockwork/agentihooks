"""A learned note's age in whole days from its stored `at`, and the mark for a note overdue a fresh check."""

from typing import Any

DAY_MS = 86_400_000
FRESH_DAYS = 14
STALE = ", check before acting"


def now_ms() -> int:
    """The wall clock in epoch milliseconds."""
    return 0


def age(note: dict[str, Any], now: int) -> str:
    """The note's age as "<n> days old", empty when it carries no integer `at`, marked with STALE past FRESH_DAYS."""
    return ""


def label(note: dict[str, Any], now: int) -> str:
    """The note's maturity with its age appended, or the bare maturity when the note carries no `at`."""
    return note["maturity"]
