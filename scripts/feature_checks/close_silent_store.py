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
NOTICES, SEAT, MAIL, REPORT, REOPENING = range(5)
COMMIT = f"https://github.com/o/r/commit/{'a' * 40}"


def survives() -> bool:
    """Whether every step of both closes leaves nothing open when missed once, and is the one named when silent."""
    return _survives((NOTICES, SEAT, MAIL), _waiting) and _survives((NOTICES, SEAT, MAIL, REPORT), _done)


def block_survives() -> bool:
    """Whether every step of a block leaves nothing open when missed once, and is the one named when silent."""
    return _survives((REOPENING, NOTICES, SEAT, MAIL), _blocked)


def _survives(steps: tuple[int, ...], close: Callable[[MagicMock, Any], str]) -> bool:
    from scripts.storage.errors import StoreError, StoreGone, StoreSilent

    errors = (StoreGone("cut"), StoreSilent("no answer"))
    try:
        missed = [_left(close, step, [error, DEFAULT]) for step in steps for error in errors]
        named = [_left(close, step, error) for step in steps for error in errors]
    except StoreError:
        return False
    return not any(missed) and all(named) and len(set(named)) == len(steps)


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


def _blocked(store: MagicMock, agent: Any) -> str:
    from scripts.swarm import after_save, cli

    behind = after_save.AfterBlock({"generation": 1, "target": "t2", "tasks": ["t2"]})
    return cli.block_agent(store, SLUG, agent, "waits on t2", MagicMock(), after=behind).get("left", "")


@contextmanager
def _played(store: MagicMock) -> Generator[tuple[MagicMock, ...]]:
    """The steps after the save in their order, none of them reaching an inbox, over a clock that only pauses move."""
    from scripts.inbox import exits
    from scripts.swarm import after_save, doc_report, prerequisite_wait, waits

    times = [0.0]

    def pause(seconds: float) -> None:
        times.append(times[-1] + seconds)

    clock = SimpleNamespace(monotonic=lambda: times[-1], sleep=pause)
    with (
        patch.object(after_save, "time", clock),
        patch.object(waits, "settle_notices") as notices,
        patch.object(exits, "settle") as mail,
        patch.object(doc_report, "report") as report,
        patch.object(prerequisite_wait, "hold") as reopening,
    ):
        yield notices, store.release, mail, report, reopening
