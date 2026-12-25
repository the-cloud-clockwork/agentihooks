"""Live check that a controller start rides out a store that does not answer twice and ends once it stays silent, asked
of the installed controller on a clock held in memory."""

from contextlib import redirect_stderr
from io import StringIO
from typing import Any
from unittest.mock import MagicMock, patch

GRACE_S = 120.0


def _start(silent: float) -> tuple[str, list[float], int, int]:
    """How a start step ends whose first ``silent`` reads get no answer, its pauses, the times it renewed the replica
    lock and the pauses whose live probe was answered. A pause lasts a second or more, so a start with more reads than
    the grace has seconds is endless."""
    from scripts.storage.errors import StoreSilent
    from scripts.swarm import controller, redis_grace
    from scripts.swarm.store import Unreachable
    from scripts.swarm_v2 import control_service

    pauses: list[float] = []
    reads: list[int] = []
    lock: Any = MagicMock()
    lock.take.return_value = True

    def step() -> str:
        reads.append(1)
        if len(reads) > GRACE_S:
            return "endless"
        if len(reads) <= silent:
            raise StoreSilent("probe")
        return "started"

    outage = redis_grace.Outage(GRACE_S, lambda: sum(pauses))
    with (
        redirect_stderr(StringIO()),
        patch.object(controller, "scheduled_wait", pauses.append),
        patch.object(controller, "_lost", side_effect=Unreachable("the lead is lost")),
        patch.object(control_service, "starting") as answered,
    ):
        answered.return_value.__exit__.return_value = False
        try:
            ended = getattr(controller, "_started")(step, {}, lock, outage)
        except Unreachable:
            ended = "ended"
        except StoreSilent:
            ended = "died"
    return ended, pauses, lock.take.call_count, answered.call_count


def rides_out() -> bool:
    """Whether a start goes on with the third read after two growing pauses, and ends before the replica lock's own
    grace when no read is answered."""
    ended, pauses, renewed, served = _start(float("inf"))
    gave_up = ended == "ended" and sum(pauses) < GRACE_S and renewed == served == len(pauses)
    return _start(2) == ("started", [1.0, 2.0], 2, 2) and gave_up
