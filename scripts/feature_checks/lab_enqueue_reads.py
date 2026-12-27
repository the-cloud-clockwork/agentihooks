"""Live check that the installed CI lab lets many units into its waiting queue with a few reads of the store, in the
order they were given, asked over records in memory."""

from typing import Any, cast

WAITING = 450
MORE = 300
READS = 12


def together() -> bool:
    """Whether `MORE` units join `WAITING` waiting ones of their head with at most `READS` reads and wait behind them
    in their order."""
    from scripts.ci_lab.queue import Queue
    from scripts.ci_lab.units import Unit
    from scripts.swarm import fresh_proof

    proof = cast(Any, fresh_proof)
    records, asked = proof._LabRecords(), list[int]()
    many = records.many

    def counted(keys: list[str]) -> dict[str, Any]:
        asked.append(len(keys))
        return many(keys)

    records.many = counted
    jobs = Queue(proof._lab_client(records))
    units = [Unit("test", f"u{number}", ("tests/a.py::t",), "") for number in range(WAITING + MORE)]
    names = [f"head:test:{unit.key}" for unit in units]
    jobs.enqueue(units[:WAITING], "head", {})
    asked.clear()
    added = jobs.enqueue(units[WAITING:], "head", {})
    return len(asked) <= READS and added == names[WAITING:] and jobs.pending() == names
