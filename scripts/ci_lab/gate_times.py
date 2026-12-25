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
    """Keep on a closed gate grade its seconds from the gate run's ask to its start, from there to the lease of the unit
    that finished last, those that unit ran and the rest, which holds the preparation of its tree and the wait for this
    pass, and return the line that shows them and names the longest. A grade no gate run asked for tells nothing."""
    if not state.asked_ms:
        return []
    ends = [(0, state.started_ms, 0)]
    for job in queue.jobs([slot.job for slot in state.units.values() if slot.job]):
        if job is not None and job.leased_ms:
            verdict = store.get(job.unit.kind, job.unit.key)
            ran = round(verdict.seconds * 1000) if verdict else 0
            ends.append((job.leased_ms + ran, job.leased_ms, ran))
    _, leased_ms, ran_ms = max(ends)
    worker_ms = max(leased_ms - state.started_ms, 0)
    parts = {START: state.started_ms - state.asked_ms, WORKER: worker_ms, RUNNING: ran_ms}
    parts[REST] = now_ms - state.asked_ms - sum(parts.values())
    state.timing = {name: max(round(spent / 1000), 0) for name, spent in parts.items()}
    shown = ", ".join(f"{seconds} s {name}" for name, seconds in state.timing.items())
    took = round((now_ms - state.asked_ms) / 1000)
    return [f"gate {state.head} took {took} s: {shown}; longest: {max(parts, key=parts.__getitem__)}"]
