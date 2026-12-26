"""Live check that the installed close of a landed fix, once its task is saved, tries a step again that the message server
missed and names a step it never answered, played over a store and a clock of its own."""

import json
from collections.abc import Generator
from contextlib import contextmanager, redirect_stdout
from io import StringIO
from types import SimpleNamespace
from typing import Any
from unittest.mock import DEFAULT, MagicMock, patch

SLUG, AGENT, TASK = "probe", "engineer@probe", "t1"
COMMIT = f"https://github.com/o/r/commit/{'a' * 40}"


def survives() -> bool:
    """Whether every step missed once leaves nothing open, and every step silent to the end is the one named."""
    from scripts.storage.errors import StoreError, StoreGone, StoreSilent

    errors = (StoreGone("cut"), StoreSilent("no answer"))
    try:
        missed = [_left(step, [error, DEFAULT]) for step in range(3) for error in errors]
        silent = [_left(step, error) for step in range(3) for error in errors]
    except StoreError:
        return False
    names = [left for left in silent if left]
    return not any(missed) and len(names) == len(silent) and len(set(names)) == 3


def _left(step: int, answers: Any) -> str:
    """What the close says is left while its step number ``step`` answers with ``answers``."""
    from scripts.swarm import cli
    from scripts.swarm.store import AgentRecord

    store, said = MagicMock(), StringIO()
    agent = AgentRecord(name=AGENT, lane="eng", task=TASK, seat=f"eng-1@{SLUG}")
    with _played(store) as steps, redirect_stdout(said):
        steps[step].side_effect = answers
        cli._leave_waiting(store, SLUG, agent, COMMIT)  # pyright: ignore[reportPrivateUsage]
    return str(json.loads(said.getvalue()).get("left", ""))


@contextmanager
def _played(store: MagicMock) -> Generator[tuple[MagicMock, MagicMock, MagicMock]]:
    """The steps after the save in their order, none of them reaching an inbox, over a clock that only pauses move."""
    from scripts.inbox import exits
    from scripts.swarm import after_save, waits

    times = [0.0]

    def pause(seconds: float) -> None:
        times.append(times[-1] + seconds)

    clock = SimpleNamespace(monotonic=lambda: times[-1], sleep=pause)
    with (
        patch.object(after_save, "time", clock),
        patch.object(waits, "settle_notices") as notices,
        patch.object(exits, "settle") as mail,
    ):
        yield notices, store.release, mail
