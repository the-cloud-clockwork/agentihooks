"""Where the time of a release gate's grade went, told once the grade closes."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from scripts.ci_lab.queue import Queue
    from scripts.ci_lab.scheduler import State
    from scripts.ci_lab.store import Store

__all__ = ["told"]

START, WORKER, RUNNING, REST = "to start", "for a worker", "running", "preparing or waiting to be read"


def told(queue: Queue, store: Store, state: State, now_ms: int) -> list[str]:
    """Keep on a gate grade that closes its seconds from the gate run's ask to its start, from there to the lease of the
    unit that finished last, those that unit ran and the rest, which holds the preparation of its tree and the wait for
    this pass, and return the line that shows them and names the longest. A unit another grade of the head began first
    counts from this grade's start. A grade no gate run asked for tells nothing."""
    if not state.asked_ms:
        return []
    start = state.started_ms
    asked = min(state.asked_ms, start)
    ends = [(start, start)]
    for job in queue.jobs([slot.job for slot in state.units.values() if slot.job]):
        if job is not None:
            verdict = store.get(job.unit.kind, job.unit.key)
            ran = round(verdict.seconds * 1000) if verdict else 0
            ends.append((min(job.leased_ms + ran, now_ms), max(job.leased_ms, start)))
    ended, leased = max(ends)
    parts = {START: start - asked, WORKER: leased - start, RUNNING: ended - leased, REST: now_ms - ended}
    state.timing = {name: round(spent / 1000) for name, spent in parts.items()}
    shown = ", ".join(f"{seconds} s {name}" for name, seconds in state.timing.items())
    took = round((now_ms - asked) / 1000)
    return [f"gate {state.head} took {took} s: {shown}; longest: {max(parts, key=parts.__getitem__)}"]
