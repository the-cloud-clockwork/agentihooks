"""Live check that the installed CI lab scheduler shows its lost and redelivered unit counts at zero before it reaped
anything, asked of a scheduler over records in memory."""

from typing import Any, cast


def zeroed() -> bool:
    from scripts.ci_lab import contract, scheduler
    from scripts.swarm import fresh_proof

    proof = cast(Any, fresh_proof)
    engine = scheduler.Scheduler(proof._lab_client(proof._LabRecords()), *cast(Any, (None, None, None)))
    served = engine.registry.render().splitlines()
    return all(f"{name} 0.0" in served for name in (contract.UNITS_LOST_TOTAL, contract.UNITS_REDELIVERED_TOTAL))
