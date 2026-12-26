"""Live check that the installed CI lab lets a unit as slow as the slow ones of its kind run unnamed, and names one that
hangs, by its kind, before its time limit stops it."""

from typing import Any, cast

HEALTHY_S = {"static": 135, "test": 156, "stats": 154, "mutant": 317}
HUNG_S = 780


def named() -> bool:
    from scripts.ci_lab import scheduler
    from scripts.ci_lab.units import Unit
    from scripts.swarm import fresh_proof

    proof = cast(Any, fresh_proof)
    client = proof._lab_client(proof._LabRecords())
    engine = scheduler.Scheduler(client, *cast(Any, (None, None, None)))
    for kind, seconds in HEALTHY_S.items():
        [name] = engine.queue.enqueue([Unit(kind, kind, ("gate",), "")], "head", {})
        job = engine.queue.job(name)
        if job is None or not engine.queue.claim(job, "worker", "token", 10**9, 1000):
            return False
        if engine.load(1000 + seconds * 1000).overdue or engine.load(1000 + HUNG_S * 1000).overdue != {kind: 1}:
            return False
        if not engine.queue.finish(job, "token", "passed"):
            return False
    return True
