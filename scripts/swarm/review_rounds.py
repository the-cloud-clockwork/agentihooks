"""Review rounds and reader launches per swarm task, kept on the ledger task so every hive reads the same review: the
third round on a counter closes review and a fourth is refused."""

import hashlib
import time
import uuid
from typing import Any, Protocol

from scripts.swarm.store import SwarmError

ROUNDS = 3
WRITES = 5
CLOSED = (
    "Review is closed after three rounds: any finding still open is fixed in a next push or filed as a follow up, "
    "then the merge proceeds."
)


class Ledger(Protocol):
    """The ledger reads and writes review state needs: one task row and a guarded update of its fields."""

    def task(self, slug: str, task_id: str) -> dict[str, Any] | None: ...

    def update_task(
        self, slug: str, task_id: str, fields: dict[str, Any], *, by: str, if_match: dict[str, Any] | None = None
    ) -> object: ...


def counter(pr_url: str) -> str:
    """The round counter a review spends: one before the task records a pull request, then one per pull request."""
    return f"rounds-{hashlib.sha256(pr_url.encode()).hexdigest()}" if pr_url else "rounds-before-pr"


def rounds(row: dict[str, Any]) -> dict[str, list[str]]:
    """The stamps a ledger task row records on each round counter, one stamp per round spent."""
    return {name: list(stamps) for name, stamps in (row.get("review_rounds") or {}).items()}


def counts(row: dict[str, Any]) -> dict[str, int]:
    """The rounds a ledger task row records on each counter."""
    return {name: len(stamps) for name, stamps in rounds(row).items()}


def stamped_at(stamp: str) -> int | None:
    """The wall clock milliseconds a round stamp opens with, or None for a stamp that carries no time."""
    clock, dash, _ = stamp.partition("-")
    return int(clock) if dash and clock.isascii() and clock.isdigit() else None


def readers(row: dict[str, Any]) -> list[str]:
    """The reader sub-agents a ledger task row records as launched."""
    return list(row.get("review_readers") or [])


def reader_launches(row: dict[str, Any]) -> dict[str, list[str]]:
    return {reader: list(calls) for reader, calls in (row.get("review_reader_launches") or {}).items()}


def held_row(slug: str, task: str, ledger: Ledger) -> dict[str, Any]:
    """The task's ledger row, refusing a task the ledger does not hold before any review write is spent on it."""
    row = ledger.task(slug, task)
    if not row:
        raise SwarmError(f"task {task} is not on ledger {slug}")
    return row


def start(slug: str, task: str, ledger: Ledger, by: str) -> dict[str, str | int]:
    """Spend one review round of the task on its ledger row, refusing a fourth on the same counter. The round adds a
    stamp of its own, its wall clock milliseconds ahead of a unique part, under a guard on the rounds it read, so a
    round racing it lands first and this one counts after it, at most five writes."""
    stamp, row = f"{int(time.time() * 1000)}-{uuid.uuid4().hex}", held_row(slug, task, ledger)
    for _ in range(WRITES):
        name, held = counter(row.get("pr_url") or ""), rounds(row)
        spent = len(held.get(name, [])) + 1
        if spent > ROUNDS:
            raise SwarmError(f"task {task} gets no fourth review round. {CLOSED}")
        fields = {"review_rounds": {**held, name: [*held.get(name, []), stamp]}}
        ledger.update_task(slug, task, fields, by=by, if_match={"review_rounds": held})
        row = ledger.task(slug, task) or {}
        if stamp in rounds(row).get(name, []):
            return {"task": task, "round": spent, **({"notice": CLOSED} if spent == ROUNDS else {})}
    raise SwarmError(f"task {task} spent no review round: its review rounds changed under each of {WRITES} writes")


def record_reader(slug: str, task: str, reader: str, ledger: Ledger, by: str, launch: str = "") -> bool:
    row = held_row(slug, task, ledger)
    for _ in range(WRITES):
        held, calls = readers(row), reader_launches(row)
        if reader in held and (not launch or reader not in calls):
            return False
        if launch and launch in calls.get(reader, []):
            return False
        fields: dict[str, Any] = {"review_readers": sorted({*held, reader})}
        guard: dict[str, Any] = {"review_readers": held}
        if launch:
            fields["review_reader_launches"] = {**calls, reader: [*calls.get(reader, []), launch]}
            guard["review_reader_launches"] = calls
        ledger.update_task(slug, task, fields, by=by, if_match=guard)
        row = ledger.task(slug, task) or {}
        recorded = launch in reader_launches(row).get(reader, []) if launch else reader in readers(row)
        if recorded:
            return True
    raise SwarmError(f"reader {reader} not recorded on task {task}: its review readers changed under {WRITES} writes")


def remove_reader(slug: str, task: str, reader: str, ledger: Ledger, by: str, launch: str = "") -> None:
    row = held_row(slug, task, ledger)
    for _ in range(WRITES):
        held, calls = readers(row), reader_launches(row)
        if reader not in held or launch and launch not in calls.get(reader, []):
            return
        remaining = [call for call in calls.get(reader, []) if call != launch]
        fields: dict[str, Any] = {"review_readers": held if remaining else [name for name in held if name != reader]}
        guard: dict[str, Any] = {"review_readers": held}
        if launch:
            fields["review_reader_launches"] = {name: ids for name, ids in calls.items() if name != reader}
            if remaining:
                fields["review_reader_launches"][reader] = remaining
            guard["review_reader_launches"] = calls
        ledger.update_task(slug, task, fields, by=by, if_match=guard)
        row = ledger.task(slug, task) or {}
        removed = launch not in reader_launches(row).get(reader, []) if launch else reader not in readers(row)
        if removed:
            return
    raise SwarmError(f"reader {reader} not removed from task {task}: its review readers changed under {WRITES} writes")
