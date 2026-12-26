"""Live check that the installed close of a landed fix, once its task is saved, tries a step again that the message server
missed and names a step it never answered, played over a store and a clock of its own."""

import json
from collections.abc import Callable, Generator
from contextlib import contextmanager, redirect_stdout
from io import StringIO
from types import SimpleNamespace
from typing import Any
from unittest.mock import DEFAULT, MagicMock, patch

SLUG, AGENT, TASK = "probe", "engineer@probe", "t1"
COMMIT = f"https://github.com/o/r/commit/{'a' * 40}"


def survives() -> bool:
    """Whether every step of both closes leaves nothing open when missed once, and is the one named when silent."""
    from scripts.storage.errors import StoreError, StoreGone, StoreSilent

    errors = (StoreGone("cut"), StoreSilent("no answer"))
    try:
        for steps, close in ((3, _waiting), (4, _done)):
            missed = [_left(close, step, [error, DEFAULT]) for step in range(steps) for error in errors]
            named = [_left(close, step, error) for step in range(steps) for error in errors]
            if any(missed) or not all(named) or len(set(named)) != steps:
                return False
    except StoreError:
        return False
    return True


def _left(close: Callable[[MagicMock, Any], str], step: int, answers: Any) -> str:
    """What ``close`` says is left while its step number ``step`` answers with ``answers``."""
    from scripts.swarm.store import AgentRecord

    store = MagicMock()
    agent = AgentRecord(name=AGENT, lane="eng", task=TASK, seat=f"eng-1@{SLUG}")
    with _played(store) as steps:
        steps[step].side_effect = answers
        return close(store, agent)


def _waiting(store: MagicMock, agent: Any) -> str:
    from scripts.swarm import cli

    said = StringIO()
    with redirect_stdout(said):
        cli._leave_waiting(store, SLUG, agent, COMMIT)  # pyright: ignore[reportPrivateUsage]
    return str(json.loads(said.getvalue()).get("left", ""))


def _done(store: MagicMock, agent: Any) -> str:
    from scripts.swarm import after_save, doc_report

    task = {"id": TASK, "state": "done", "pr_url": COMMIT, doc_report.ITEMS: ["Item 1"]}
    return after_save.done(store, MagicMock(), SLUG, agent, task, 1).get("left", "")


@contextmanager
def _played(store: MagicMock) -> Generator[tuple[MagicMock, ...]]:
    """The steps after the save in their order, none of them reaching an inbox, over a clock that only pauses move."""
    from scripts.inbox import exits
    from scripts.swarm import after_save, doc_report, waits

    times = [0.0]

    def pause(seconds: float) -> None:
        times.append(times[-1] + seconds)

    clock = SimpleNamespace(monotonic=lambda: times[-1], sleep=pause)
    with (
        patch.object(after_save, "time", clock),
        patch.object(waits, "settle_notices") as notices,
        patch.object(exits, "settle") as mail,
        patch.object(doc_report, "report") as report,
    ):
        yield notices, store.release, mail, report
