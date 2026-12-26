"""The fresh session check that one CI lab worker runs a Semgrep unit beside another one or beside the test count."""

from types import SimpleNamespace
from typing import Any, cast

SCAN = "semgrep/scan"
BESIDE = ("semgrep/gates", "test-count/probe")


def side_by_side() -> bool:
    """Whether a worker of the lab's 4 GiB that runs a Semgrep unit is granted a second one, and the test count, within
    the memory the first leaves."""
    from scripts.ci_lab import requirements
    from scripts.ci_lab.leases import Leases
    from scripts.ci_lab.queue import Job, charged
    from scripts.ci_lab.units import Unit

    lent = 4 * requirements.GIB - requirements.OVERHEAD
    left = lent - requirements.memory_for("static", (SCAN,))

    def nothing(*_: object) -> list[Any]:
        return []

    def taken(name: str) -> list[str]:
        unit = Unit(kind="static", key=name, members=(name,))
        job = Job(name, "probe", unit, charged([unit])[name], "pending", 0, "", "")
        queue = SimpleNamespace(
            waiting=lambda: [(name, lambda: job)], claim=lambda *_: True, offer=nothing, leased=nothing, jobs=nothing
        )
        lab = Leases(cast(Any, queue), 1, lambda: 0, lambda _: None, 1)
        return [grant.job for grant in lab.lease("worker", 4, frozenset(), 0, left, lent)]

    return [taken(name) for name in BESIDE] == [[name] for name in BESIDE]
