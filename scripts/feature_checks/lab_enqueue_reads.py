"""Live checks that the installed CI lab lets many units into its waiting queue, and takes many out of it, with a few
reads of the store and keeps the order of the waiting ones, asked over records in memory."""

from typing import Any, cast

WAITING = 450
MORE = 300
READS = 12


def _counted() -> tuple[Any, list[int]]:
    """A lab queue over records in memory, and how many keys each of its reads named."""
    from scripts.ci_lab.queue import Queue
    from scripts.swarm import fresh_proof

    proof = cast(Any, fresh_proof)
    records, asked = proof._LabRecords(), list[int]()
    many = records.many

    def counted(keys: list[str]) -> dict[str, Any]:
        asked.append(len(keys))
        return many(keys)

    records.many = counted
    return Queue(proof._lab_client(records)), asked


def _units(count: int) -> list[Any]:
    from scripts.ci_lab.units import Unit

    return [Unit("test", f"u{number}", ("tests/a.py::t",), "") for number in range(count)]


def together() -> bool:
    """Whether `MORE` units join `WAITING` waiting ones of their head with at most `READS` reads and wait behind them
    in their order."""
    jobs, asked = _counted()
    units = _units(WAITING + MORE)
    names = [f"head:test:{unit.key}" for unit in units]
    jobs.enqueue(units[:WAITING], "head", {})
    asked.clear()
    added = jobs.enqueue(units[WAITING:], "head", {})
    return len(asked) <= READS and added == names[WAITING:] and jobs.pending() == names


def _left(call: str) -> bool:
    jobs, asked = _counted()
    stay = jobs.enqueue(_units(WAITING), "other", {})
    leave = jobs.enqueue(_units(MORE), "head", {})
    asked.clear()
    gone = jobs.retire(leave) if call == "retire" else getattr(jobs, call)("head")
    return len(asked) <= READS and sorted(gone) == sorted(leave) and jobs.pending() == stay


def removed() -> bool:
    """Whether `MORE` units dropped, superseded or retired leave with at most `READS` reads each time, and the
    `WAITING` units of another head keep their order."""
    return all(map(_left, ("drop", "supersede", "retire")))
