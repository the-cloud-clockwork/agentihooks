"""Live check that the grade links the CI lab prints name the port the home network reads, asked of the installed code
over one made up grade and one made up push."""

from collections.abc import Iterable
from io import StringIO
from types import SimpleNamespace
from typing import Any, cast

HEAD = "a" * 40
BASE = "b" * 40
LAB = "https://lab:8800"


def _accepted(subject: str, event: object) -> bool:
    return True


def open_port() -> bool:
    """Whether a relayed check run and the line a pusher reads both link the grade on the metrics port."""
    from scripts.ci_lab import contract, relay
    from scripts.ci_lab.remote import post_receive
    from scripts.ci_lab.scheduler import State
    from scripts.ci_lab.units import Priority

    page = f"https://lab:{contract.METRICS_PORT}/grades/{HEAD}"
    state: Any = SimpleNamespace(
        units={}, gates={}, head=HEAD, base=BASE, tier=Priority.PULL_REQUEST, run="probe", grader=BASE
    )
    environ = {
        post_receive.REPOSITORY: "https://github.com/a/b",
        post_receive.ACTOR: "probe",
        post_receive.LAB_URL: LAB,
    }
    pushed: Iterable[str] = [f"{'0' * 40} {HEAD} refs/grade/probe"]
    events: Any = SimpleNamespace(publish=_accepted)
    printed = StringIO()
    post_receive.run(pushed, environ, events, lambda sha: BASE, printed)
    linked = relay.output(cast(State, state), "lint", LAB).details
    return linked == page and printed.getvalue() == f"lab grade: {page}\n"
