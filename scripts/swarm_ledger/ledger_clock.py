"""The clock of the ledgers' life."""

import sys
from collections.abc import Callable, Iterable, Mapping
from dataclasses import replace

import ledger_core as core

from scripts.swarm_ledger import ledger_life as life
from scripts.swarm_ledger.repository import bin_storage

States = Callable[[Iterable[str]], Mapping[str, str | None]]


def turn(states: States, stop: Callable[[str], str], now: int | None = None) -> list[life.Move]:
    now = core.now_ms() if now is None else now
    if bin_storage.begin(now):
        return []
    rows, marks = bin_storage.standing()
    seen = states([row["slug"] for row in rows if marks.where(row["slug"]) == life.HOME])
    paused = life.paused_since(rows, marks, seen, now)
    due = life.due(rows, replace(marks, paused=paused), seen, now)
    if not due and paused == marks.paused and not life.expired(marks.trash, now):
        return []
    if not bin_storage.claim(now):
        return []
    running = [move.slug for move in due if seen.get(move.slug) not in (None, "stopped")]
    held = {slug for slug in running if refused(slug, stop)}
    return bin_storage.settle(seen, held, now) + bin_storage.purge(now)


def refused(slug: str, stop: Callable[[str], str]) -> bool:
    error = stop(slug)
    if error:
        sys.stderr.write(f"ledger {slug} not archived, stop failed: {error}\n")
    return bool(error)
