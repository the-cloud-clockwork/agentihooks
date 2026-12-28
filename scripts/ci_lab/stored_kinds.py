"""Counts the messages the lab's steps stored in its records by what they hold, for the scheduler's turn line.

A step also stores a check message for each record it read and did not change, so the count shows what fills the stream."""

from collections import Counter
from collections.abc import Iterable
from threading import Lock

from scripts.events.record_names import CHECKS, HEADS, PARTS

__all__ = ["STORED", "Stored", "kind"]


def kind(subject: str) -> str:
    """What the record of a stored subject holds: the first name of its key, for the queue the second one too. What
    follows names a commit, a job or a generation, so it is left out and the kinds stay few. It is asked once the write
    is stored, so any other subject is one of `other` and none raises."""
    match subject.split(".")[2:]:
        case [family, *_] if family == CHECKS:
            return "check"
        case [family, _, first, *rest] if family in (HEADS, PARTS):
            held = " ".join([first, *rest[:1]]) if first == "queue" else first
            return f"{held} part" if family == PARTS else held
        case _:
            return "other"


class Stored:
    """The messages stored since they were last taken, by kind, the steps they came in and those sent as a batch, which
    are the ones of more than one message."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._kinds, self._steps, self._batches = Counter[str](), 0, 0

    def add(self, subjects: Iterable[str]) -> None:
        kinds = Counter(map(kind, subjects))
        with self._lock:
            self._kinds.update(kinds)
            self._steps += 1
            if kinds.total() > 1:
                self._batches += 1

    def take(self) -> tuple[Counter[str], int, int]:
        with self._lock:
            taken = self._kinds, self._steps, self._batches
            self._kinds, self._steps, self._batches = Counter[str](), 0, 0
        return taken


STORED = Stored()
