"""Live check that a walk of the installed CI lab's waiting units reads none that a walk beside it read meanwhile."""

from collections import Counter
from collections.abc import Iterator, Sequence
from typing import Any

WAITING = 1200


def shared() -> bool:
    """Whether two walks begun together over `WAITING` units, the second going on once the first ended, and a third
    after them name the same units in the same order and read each of them once."""
    from scripts.ci_lab.queue import DEFAULT, Job, Queue
    from scripts.ci_lab.units import Unit

    asked = Counter[str]()
    units = [Unit("test", f"u{number:04}", ("tests/a.py::t",), "") for number in range(WAITING)]
    records = {f"head:test:{unit.key}": unit for unit in units}
    order = [(name, float(number)) for number, name in enumerate(records)]

    class Store:
        def cuts(self) -> int:
            return 0

        def zrange(self, *_: Any, **__: Any) -> list[tuple[str, float]]:
            return order

    class Counted(Queue):
        def jobs(self, jobs: Sequence[str]) -> Iterator[Job | None]:
            asked.update(jobs)
            return iter([Job(name, "head", records[name], DEFAULT, "pending", 0, "", "") for name in jobs])

    lab = Counted(Store())
    first, second = lab.waiting(), lab.waiting()
    begun = [next(first), next(second)]
    walks = [[begun[0], *first], [begun[1], *second], [*lab.waiting()]]
    read = [[job.id for _, call in walk if (job := call()) is not None] for walk in walks]
    return read == [[*records]] * 3 and asked == Counter(records.keys())
