"""The result lines of the detached seat launches, which leave the store once the pass took the step that read them."""

import json
from collections.abc import Callable
from contextvars import ContextVar
from typing import Any

from scripts.tick.ports.records import RevisionConflict
from scripts.tick.step import Domain, Write

REMOVALS: ContextVar[list[Write] | None] = ContextVar("launch_line_removals", default=None)


def results_key(store: Any, slug: str, lane: str) -> str:
    return store.key(slug, "seat-launch-results", lane)


def domain(lane: str) -> Domain:
    return Domain(f"launch lines:{lane}")


def reporting(store: Any, slug: str, lane: str, work: Callable[[], list[str]]) -> list[str]:
    """The result lines of the lane's ended launches ahead of the actions of ``work``. Once ``work`` returned, the
    lines read leave the store: through the write a tick step returns from ``REMOVALS``, applied only when the pass
    takes the step's return, or at once outside a step. A step that fails or is cut leaves them for the next pass."""
    queue = results_key(store, slug, lane)
    entries: list[str] = store.redis.lrange(queue, 0, -1)
    actions = [*(line for entry in entries for line in json.loads(entry)), *work()]
    if entries:
        removal = Write(domain(lane), queue, len(entries))
        if (removals := REMOVALS.get()) is None:
            remove(store, removal)
        else:
            removals.append(removal)
    return actions


def launching(call: Callable[[Any, Callable[[str], Any]], Any]) -> Callable[[Any, Callable[[str], Any]], Any]:
    """Wrap a tick step's ``call`` to return the removal of the launch lines it reports as a write beside its
    actions."""

    def run(tick: Any, get: Callable[[str], Any]) -> Any:
        removals: list[Write] = []
        token = REMOVALS.set(removals)
        try:
            return [*(call(tick, get) or []), *removals]
        finally:
            REMOVALS.reset(token)

    return run


def remove(store: Any, write: Write) -> None:
    """Remove the oldest lines ``write`` counts, so a line added since the read stays. A removal the store does not
    answer is a conflict, and the next pass may report those lines again."""
    from scripts.storage.errors import StoreGone, StoreSilent

    try:
        store.redis.ltrim(write.key, write.value, -1)
    except (StoreGone, StoreSilent) as exc:
        raise RevisionConflict(f"the store did not answer the removal of {write.key}") from exc
