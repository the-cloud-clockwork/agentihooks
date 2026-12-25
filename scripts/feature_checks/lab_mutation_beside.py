"""Live check that the CI lab starts a release gate while the mutation units of an agent branch are prepared, asked of the
installed scheduler over made up heads."""

import json
from threading import Event
from typing import Any
from unittest.mock import MagicMock

REPO = "https://github.com/probe/probe"
AGENT = "a" * 40
GATE = "b" * 40
BASE = "c" * 40
WAIT_S = 10.0


def _request(head: str) -> Any:
    from scripts.ci_lab.intake import GradeRequest
    from scripts.ci_lab.units import Priority

    return GradeRequest(REPO, head, BASE, Priority.PULL_REQUEST, "probe", False, gate=head == GATE)


def gate_first() -> bool:
    """Whether a gate that began to wait last is looked at before an older head of its class."""
    from scripts.ci_lab import scheduler

    installed: Any = scheduler
    waiting = [
        (head, json.dumps({"request": {"tier": 1, "gate": head == GATE}, "since": since}))
        for head, since in ((AGENT, 1), (GATE, 2))
    ]
    return [name for name, _ in sorted(waiting, key=installed._urgency)] == [GATE, AGENT]


def started_beside() -> bool:
    """Whether a start holds an agent branch while its units are prepared and grades a gate meanwhile."""
    from scripts.ci_lab import mutation_build, scheduler

    installed: Any = scheduler.Scheduler
    released = Event()
    lab: Any = MagicMock()
    lab.builds = mutation_build.Builds(beside=True)
    lab.grade.return_value = lab._merge_group.return_value = None
    lab._supersede.return_value = lab._replace_others.return_value = {}

    def resolution(request: Any, _: int) -> tuple[Any, bool]:
        return request, False

    lab._merge_resolution.side_effect = resolution

    def build(_: mutation_build.Stats) -> mutation_build.Gates:
        released.wait(WAIT_S)
        return {}

    def expand(request: Any) -> scheduler.Plan:
        if request.head == AGENT and lab.builds.found(request) is None:
            lab.builds.prepare(request, build)
        return scheduler.Plan(request.head, BASE, {})

    lab.ports.expander.expand.side_effect = expand
    held = 0
    try:
        for _ in range(2):
            try:
                installed._start(lab, _request(AGENT), "agent", "", 0, "agent", 0)
            except mutation_build.Preparing:
                held += 1
        return held == 2 and installed._start(lab, _request(GATE), "gate", "", 0, "gate", 0).startswith("grading ")
    finally:
        released.set()


def kept() -> bool:
    """Whether the installed lab looks at a gate first and prepares an agent branch beside its pass."""
    return gate_first() and started_beside()
