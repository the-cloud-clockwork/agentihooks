import json
import signal
import sys
import threading
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
from types import FrameType
from typing import Any, cast

from scripts.swarm import ledger_events
from scripts.swarm.after_save import block_agent
from scripts.swarm.store import AgentRecord, RedisStore, SwarmError
from scripts.swarm_ledger import workflow_task

STEP_SECONDS = 120.0
TOTAL_SECONDS = 300.0


class _Deadline(BaseException):
    pass


class CloseSteps:
    def __init__(self) -> None:
        self.started = time.monotonic()
        self.ends = self.started + TOTAL_SECONDS
        self.name = "start close"
        self.limit = TOTAL_SECONDS

    def expired(self, signum: int, frame: FrameType | None) -> None:
        raise _Deadline(self.name)

    def begin(self, name: str) -> None:
        self.name = name
        self.limit = min(STEP_SECONDS, self.ends - time.monotonic())
        if self.limit <= 0:
            raise _Deadline(name)
        signal.setitimer(signal.ITIMER_REAL, self.limit)
        print(f"close: {name} (limit {self.limit:g}s; total limit {TOTAL_SECONDS:g}s)", file=sys.stderr, flush=True)

    def call[T](self, name: str, operation: Callable[..., T], *args: Any) -> T:
        self.begin(name)
        return operation(*args)


@contextmanager
def bounded() -> Generator[CloseSteps]:
    if not hasattr(signal, "setitimer") or threading.current_thread() is not threading.main_thread():
        raise SwarmError("close deadlines require a POSIX main thread; retry swarm done from its command line")
    steps = CloseSteps()
    previous = signal.getsignal(signal.SIGALRM)
    timer = signal.getitimer(signal.ITIMER_REAL)
    signal.signal(signal.SIGALRM, steps.expired)
    try:
        signal.setitimer(signal.ITIMER_REAL, TOTAL_SECONDS)
        try:
            yield steps
        except _Deadline as exc:
            outcome = ""
            if steps.name == "save task":
                outcome = " The write outcome is unknown; the saved operation is kept for reconciliation."
            raise SwarmError(
                f"close: {steps.name} timed out within {steps.limit:g}s (total limit {TOTAL_SECONDS:g}s)."
                f"{outcome} No unanswered proof counts as passed. Check that step's service and retry the same "
                "swarm done command; every proof is checked again."
            ) from exc
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)
        delay, interval = timer
        if delay:
            delay = max(0.000001, delay - (time.monotonic() - steps.started))
        signal.setitimer(signal.ITIMER_REAL, delay, interval)


_CURRENT: ContextVar[CloseSteps] = ContextVar("close_steps")


def current() -> CloseSteps:
    return _CURRENT.get()


def command[T, **P](operation: Callable[P, T]) -> Callable[P, T]:
    @wraps(operation)
    def _run(*args: P.args, **kwargs: P.kwargs) -> T:
        with bounded() as steps:
            token = _CURRENT.set(steps)
            try:
                return operation(*args, **kwargs)
            finally:
                _CURRENT.reset(token)

    return _run


def workflow_proof(
    store: RedisStore, slug: str, agent: AgentRecord, ledger: Any, row: dict[str, Any]
) -> dict[str, Any] | None:
    workspace = row.get("workspace")
    notes = workflow_task.exhausted_notes(workspace)
    if notes is None:
        return workflow_task.proof(workspace)
    left = block_agent(store, slug, agent, notes, ledger)
    ended = {"task": agent.task, "state": "blocked", **left}
    print(json.dumps({**ended, "next": "stop now; the swarm closes this session"}))
    return None


def close_members(ledger: Any, slug: str, agent: AgentRecord, lead: dict[str, Any], fields: dict[str, Any]) -> None:
    for member in cast(list[str], lead.get("group_members") or []):
        task = ledger.task(slug, member)
        if task is not None and task["state"] != "done":
            ledger.update_task(slug, member, fields, by=agent.name)


def pull_reader(url: str, pull: ledger_events.PullRequest | None) -> Callable[[str], ledger_events.PullRequest | None]:
    return lambda target: pull if target == url else ledger_events.view(target)
