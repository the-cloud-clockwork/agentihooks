"""The focus_push steps of the tick."""

from collections.abc import Callable
from typing import Any

from scripts.tick import registry
from scripts.tick.step import Lane
from scripts.tick.steps import CallStep


def _focus_id_push(tick: Any, get: Callable[[str], Any]) -> list[str]:
    """Return the actions of the focus id push step, given the tick module and a reader of the pass state."""
    return []


registry.register(
    CallStep(
        "focus id push",
        "wrapper phases",
        _focus_id_push,
        needs=frozenset(),
        reads=frozenset(),
        writes=frozenset(),
        lane=Lane("slow"),
        effects=frozenset({"coordination", "inbox"}),
        feature="swarm-focus-id-push",
    )
)
