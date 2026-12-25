"""The fresh session check that one CI lab worker keeps room for a waiting type check while the others go on."""

from functools import partial
from types import SimpleNamespace
from typing import Any, cast

TYPE_CHECK = "type-gate/probe"
LINT = "lint/probe"


def room_kept() -> bool:
    """Whether, with a type check queued ahead of a lint unit and two workers that each run one small unit, the first
    takes nothing, the second takes the lint unit and the first takes the type check once its memory is free."""
    from scripts.ci_lab import requirements
    from scripts.ci_lab.leases import Leases
    from scripts.ci_lab.queue import Job, charged
    from scripts.ci_lab.units import Unit

    units = [Unit(kind="static", key=name, members=(name,)) for name in (TYPE_CHECK, LINT)]
    needs = charged(units)
    pending = {unit.key: Job(unit.key, "probe", unit, needs[unit.key], "pending", 0, "", "") for unit in units}

    def waiting() -> list[tuple[str, partial[Job | None]]]:
        return [(job, partial(pending.get, job)) for job in pending]

    def claim(job: Job, *_: object) -> bool:
        return pending.pop(job.id, None) is not None

    def nothing(*_: object) -> list[Any]:
        return []

    queue = SimpleNamespace(waiting=waiting, claim=claim, offer=nothing, leased=nothing, jobs=nothing)
    lab = Leases(cast(Any, queue), 1, lambda: 0, lambda _: None, 1)
    whole = needs[TYPE_CHECK].memory_bytes + requirements.OVERHEAD
    busy = whole - needs[LINT].memory_bytes

    def taken(worker: str, free: int) -> list[str]:
        return [grant.job for grant in lab.lease(worker, 5, frozenset(), 0, free, whole)]

    return [taken("first", busy), taken("second", busy), taken("first", whole)] == [[], [LINT], [TYPE_CHECK]]
