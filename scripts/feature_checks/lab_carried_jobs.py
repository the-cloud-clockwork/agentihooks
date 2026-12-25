"""Live check that a newer head in the CI lab takes over only the jobs the queue still holds, asked of the installed
code over made up jobs."""

from collections.abc import Callable
from typing import Any
from unittest.mock import MagicMock

REPO = "https://github.com/probe/probe"
HEAD = "a" * 40
BASE = "b" * 40


def held_only() -> bool:
    """Whether a start that replaces a grade with a running job and a lost one hands over the running one alone, both
    read from the queue in one step."""
    from scripts.ci_lab import scheduler
    from scripts.ci_lab.intake import GradeRequest
    from scripts.ci_lab.queue import Queue
    from scripts.ci_lab.units import Priority, Unit

    lab: Any = MagicMock()
    client: Any = MagicMock()
    pipe: Any = MagicMock()
    pipe.hgetall.return_value, pipe.get.return_value, pipe.hget.return_value = {}, None, None
    client.pipeline.return_value.execute.return_value = ["leased", None]

    def transaction(store: Callable[[Any], None], *_: str) -> None:
        store(pipe)

    def resolution(request: Any, _: int) -> tuple[Any, bool]:
        return request, False

    lab.queue = Queue(client)
    lab.client.transaction.side_effect = transaction
    lab.grade.return_value = lab._merge_group.return_value = None
    lab.builds.wait.return_value = None
    lab._supersede.return_value = {"static:running": "running", "static:lost": "lost"}
    lab._replace_others.return_value = {}
    lab._merge_resolution.side_effect = resolution
    lab._place.return_value = "static:running"
    gates = {"lint": (Unit("static", "running", ("lint",)),)}
    lab.ports.expander.expand.return_value = scheduler.Plan(HEAD, BASE, gates)
    installed: Any = scheduler.Scheduler
    request = GradeRequest(REPO, HEAD, BASE, Priority.PULL_REQUEST, "probe", False)
    installed._start(lab, request, "probe", "", 0, "probe", 0)
    taken = dict(lab._place.call_args.args[3])
    return taken == {"static:running": "running"} and client.pipeline.call_count == 1
