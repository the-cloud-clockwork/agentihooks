"""The note_index steps of the tick."""

from collections.abc import Callable
from typing import Any

from scripts.tick import registry
from scripts.tick.step import Lane
from scripts.tick.steps import CallStep


def _note_index_fill(tick: Any, get: Callable[[str], Any]) -> list[str]:
    """Return the actions of the note index fill step, given the tick module and a reader of the pass state."""
    return []


registry.register(
    CallStep(
        "note index fill",
        "wrapper metrics",
        _note_index_fill,
        needs=frozenset(),
        reads=frozenset(),
        writes=frozenset(),
        lane=Lane("slow"),
        effects=frozenset({"host"}),
        feature="note-write-bounded-index",
    )
)
