"""Live check that the installed CI lab tells the age of one unit: units that follow each other never add up, and one long
unit shows its whole age."""

from typing import Any, cast

NORMAL_S = 327
LONG_S = 957


def told() -> bool:
    from scripts.ci_lab import scheduler
    from scripts.ci_lab.units import Unit
    from scripts.swarm import fresh_proof

    proof = cast(Any, fresh_proof)
    client = proof._lab_client(proof._LabRecords())
    engine = scheduler.Scheduler(client, *cast(Any, (None, None, None)))
    start = 1000
    for key, seconds in (("a", NORMAL_S), ("b", NORMAL_S), ("c", NORMAL_S), ("d", LONG_S)):
        [name] = engine.queue.enqueue([Unit("static", key, ("gate",), "")], "head", {})
        job = engine.queue.job(name)
        if job is None or not engine.queue.claim(job, "worker", "token", 10**9, start):
            return False
        start += seconds * 1000
        if engine.load(start).oldest != {"static": seconds} or not engine.queue.finish(job, "token", "passed"):
            return False
    return True
