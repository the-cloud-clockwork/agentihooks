"""Live check that a pass of the installed CI lab scheduler leaves its quiet grades alone without reading the records of
their open units, and still moves a grade once one of its units finished, asked over records in memory."""

from typing import Any, cast

WAITING = 450
GRADES = 3
LATER_MS = 10_000


def unread() -> bool:
    """Whether `GRADES` grades of `WAITING` pending units each settle from a few records, and only the grade one of
    whose units was leased and finished moves after it."""
    from scripts.ci_lab import scheduler
    from scripts.ci_lab.grade_state import Slot, State
    from scripts.ci_lab.units import Priority, Unit
    from scripts.swarm import fresh_proof

    proof = cast(Any, fresh_proof)
    records = proof._LabRecords()
    client = proof._lab_client(records)
    engine = cast(Any, scheduler.Scheduler(client, *cast(Any, (None, None, None))))
    runs = [f"run-{number}" for number in range(GRADES)]
    names: dict[str, list[str]] = {}
    for number, run in enumerate(runs):
        head = str(number) * 40
        units = [Unit("test", f"u{at}", ("tests/a.py::t",), "") for at in range(WAITING)]
        names[run] = engine.queue.enqueue(units, head, {})
        slots = {f"test:u{at}": Slot("test", f"u{at}", [], job=job) for at, job in enumerate(names[run])}
        tier = int(Priority.PROMOTION)
        state = State(run, "o/r", head, "b" * 40, tier, "lane", "", "", scheduler.Flags(), {}, [], units=slots)
        state.hold = LATER_MS
        engine.save(state)
        client.sadd(scheduler.LIVE, run)
    engine._survey()

    def quiet() -> list[str]:
        pending = frozenset(engine.queue.pending())
        return [run for run in runs if engine._settled(engine._quiets[run], pending, 1000)]

    first = quiet()
    before = records.sent
    again = quiet()
    sent = records.sent - before
    job = engine.queue.job(names[runs[0]][0])
    ended = engine.queue.claim(job, "worker", "token", 100, 50) and engine.queue.finish(job, "token", "passed")
    return bool(ended) and first == again == runs and sent < WAITING and quiet() == runs[1:]
