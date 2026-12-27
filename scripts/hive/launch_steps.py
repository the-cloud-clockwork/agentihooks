"""The milliseconds of each step of one launch on a hive, from its claim to the launch command and after it, printed as
one line. Nothing is timed outside ``on``, so a launch no hive claimed stays silent."""

import sys
import time
from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any, cast

if TYPE_CHECKING:
    from scripts.swarm_v2.runtime.base import Outcome, SpawnRequest

CLAIMED_ENV = "AGENTIHOOKS_START_CLAIMED_MS"
TOTAL = "claim_to_launch_ms"


def clock() -> int:
    """Milliseconds of the machine's monotonic clock, which every process of one boot shares."""
    return time.monotonic_ns() // 1_000_000


class Steps:
    """The times of one launch: ``marks`` up to its launch command, whose sum is ``total``, and ``then`` those after."""

    def __init__(self, claimed: int | None = None) -> None:
        self.claimed = self.last = clock() if claimed is None else claimed
        self.marks: dict[str, int] = {}
        self.then: dict[str, int] = {}
        self.total: int | None = None

    def mark(self, step: str) -> None:
        now, marks = clock(), self.marks if self.total is None else self.then
        marks[step] = marks.get(step, 0) + now - self.last
        self.last = now

    def launched(self, step: str) -> None:
        self.mark(step)
        if self.total is None:
            self.total = self.last - self.claimed

    def line(self, live: bool) -> str:
        ended = f"launched after {self.total}" if live else f"failed after {self.last - self.claimed}"
        named = " ".join(f"{step}={ms}" for step, ms in self.marks.items())
        after = "".join(f" {step}={ms}" for step, ms in self.then.items())
        return f"{ended} ms {named}{' then' if after else ''}{after}"


CURRENT: ContextVar[Steps | None] = ContextVar("hive_launch_steps", default=None)


@contextmanager
def on(steps: Steps) -> Generator[None, None, None]:
    """Times the launch the block makes with ``steps``."""
    token = CURRENT.set(steps)
    try:
        yield
    finally:
        CURRENT.reset(token)


def mark(step: str) -> None:
    """Adds the time since the last mark of the running launch to ``step``."""
    if steps := CURRENT.get():
        steps.mark(step)


def launched(step: str) -> None:
    """Marks ``step`` as the last one before the launch command, which closes the total."""
    if steps := CURRENT.get():
        steps.launched(step)


def claimed() -> int:
    """When the running launch was claimed, or now when none is timed."""
    steps = CURRENT.get()
    return steps.claimed if steps else clock()


def report(swarm: str, task: str, agent: str, hive: str, live: bool) -> dict[str, int]:
    """Prints the line of the running launch and returns its total for the agent's launch timings; none of both when
    no launch is timed or a live one never named its launch command, and no total for a failed one."""
    steps = CURRENT.get()
    if steps is None or (live and steps.total is None):
        return {}
    print(f"hive: launch swarm={swarm} task={task} agent={agent} hive={hive} {steps.line(live)}", file=sys.stderr)
    return {TOTAL: steps.total} if live and steps.total is not None else {}


def spawn(runtime: Any, request: "SpawnRequest", hive: str) -> "tuple[Outcome, dict[str, int]]":
    """The outcome of the runtime's spawn and the total to record; the line is printed however the spawn ends."""
    live, asked = False, cast(Any, request)
    try:
        outcome: Outcome = runtime.spawn(request)
        live = outcome.ok
    finally:
        mark("bind")
        timed = report(asked.config.slug, asked.task.get("id", ""), asked.name, hive, live)
    return outcome, timed
