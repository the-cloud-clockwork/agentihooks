"""Live check that the installed CI lab puts a unit that must run again in the class of the grade that needs it, asked
over one scheduler pass on records in memory."""

from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock

REPO = "https://github.com/example/repo"
HEAD, OTHER = "a" * 40, "b" * 40


def in_the_class_that_needs_it() -> bool:
    """Whether two units queued as backfill that a dev push needs too, one with a lost worker and one that crashed,
    come back around the unit another dev push waits for: the lost one before it and the crashed one after it, both
    before a backfill unit that waited longer."""
    from scripts.ci_lab import scheduler
    from scripts.ci_lab.objects import LocalObjects
    from scripts.ci_lab.outcomes import CRASH
    from scripts.ci_lab.units import Priority, Unit
    from scripts.swarm import fresh_proof

    def reachable(repo: str, head: str) -> bool:
        return True

    proof, checks = cast(Any, fresh_proof), MagicMock()
    checks.return_value.post.return_value = 1
    inbox = SimpleNamespace(heads=list, confirm=lambda: None)
    client, dev, backfill = proof._lab_client(proof._LabRecords()), int(Priority.PROMOTION), int(Priority.BACKFILL)
    with TemporaryDirectory() as folder:
        expander = SimpleNamespace(reachable=reachable)
        ports = scheduler.Ports(cast(Any, inbox), cast(Any, expander), checks, frozenset)
        engine = scheduler.Scheduler(client, LocalObjects(Path(folder)), ports, scheduler.Settings(frozenset()))
        jobs = engine.queue
        units = [Unit("mutant", name, (name,), "") for name in ("lost", "crashed")]
        lost, crashed = jobs.enqueue(units, HEAD, {}, rank=backfill)
        for held in jobs.jobs([lost, crashed]):
            if held is None or not jobs.claim(held, "probe", "token", 1, 0):
                return False
            if held.id == crashed and not jobs.finish(held, "token", CRASH):
                return False
        [audit] = jobs.enqueue([Unit("static", "audit", ("lint",), "")], OTHER, {}, rank=backfill)
        [waiting] = jobs.enqueue([Unit("static", "dev", ("lint",), "")], OTHER, {}, rank=dev)
        state = scheduler.State("run", REPO, HEAD, "", dev, "dev", "", "", scheduler.Flags(), {}, [])
        state.units = {job: scheduler.Slot("mutant", job, [], job) for job in (lost, crashed)}
        client.sadd(scheduler.LIVE, "run")
        engine.save(state)
        engine.tick(1000)
        return jobs.pending() == [lost, waiting, crashed, audit]
