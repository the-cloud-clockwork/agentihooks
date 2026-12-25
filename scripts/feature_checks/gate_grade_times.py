"""Live check that the closed grade of a release gate says where its time went, asked of the installed code over one made
up grade."""

from typing import Any
from unittest.mock import MagicMock

HEAD = "a" * 40
LINE = (
    f"gate {HEAD} took 99 s: 60 s to start, 10 s for a worker, 9 s running, 20 s preparing or waiting to be read; "
    "longest: to start"
)


def _lines(asked_ms: int) -> list[str]:
    """The lines the installed lab prints as a grade closes at 100 seconds, asked for at the time given, started at 61
    seconds, whose one unit a worker took at 71 seconds and ran for 9."""
    from scripts.ci_lab import gate_times

    state: Any = MagicMock(head=HEAD, asked_ms=asked_ms, started_ms=61_000, units={"lint": MagicMock(job="job")})
    queue: Any = MagicMock()
    queue.jobs.return_value = [MagicMock(leased_ms=71_000)]
    store: Any = MagicMock()
    store.get.return_value = MagicMock(seconds=9.0)
    return gate_times.told(queue, store, state, 100_000)


def told() -> bool:
    """Whether a gate grade tells its times with the longest named, and a grade no gate run asked for tells none."""
    return _lines(1_000) == [LINE] and _lines(0) == []
