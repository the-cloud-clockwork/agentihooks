"""Counts the messages the lab's steps stored in its records by what they hold, for the scheduler's turn line.

A step also stores a check message for each record it read and did not change, so the count shows what fills the stream."""

from collections import Counter
from collections.abc import Iterable
from threading import Lock

from scripts.events.record_names import CHECKS, HEADS, PARTS

__all__ = ["STORED", "Stored", "kind"]


def kind(subject: str) -> str:
    """What the record of a stored subject holds: the first name of its key, for the queue the second one too. What
    follows names a commit, a job or a generation, so it is left out and the kinds stay few."""
    _, _, sort, *key = subject.split(".")
    if sort == CHECKS:
        return "check"
    if sort not in (HEADS, PARTS):
        return "other"
    _, *names = key
    held = " ".join(names[: 2 if names[0] == "queue" else 1])
    return f"{held} part" if sort == PARTS else held


class Stored:
    """The messages stored since they were last taken, by kind, and the batches they came in."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._kinds, self._batches = Counter[str](), 0

    def add(self, subjects: Iterable[str]) -> None:
        kinds = Counter(map(kind, subjects))
        with self._lock:
            self._kinds.update(kinds)
            self._batches += 1

    def take(self) -> tuple[Counter[str], int]:
        with self._lock:
            taken = self._kinds, self._batches
            self._kinds, self._batches = Counter[str](), 0
        return taken


STORED = Stored()
