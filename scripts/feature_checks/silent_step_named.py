"""Live check that the installed close says each step before it starts, and that a proof that never answers ends it in
time with the name of that step and saves nothing, played with every proof answered here."""

import io
import time
from argparse import Namespace
from collections.abc import Callable
from contextlib import redirect_stderr, redirect_stdout
from typing import Any
from unittest.mock import MagicMock, patch

SLUG = TASK = "probe"
COMMIT = f"https://github.com/o/r/commit/{'a' * 40}"
READ, REVIEW, LANDING, SHOWN, SAVE = "read task", "review proof", "landing proof", "shown proof", "save task"
STEPS = (READ, REVIEW, LANDING, SHOWN, SAVE)
STEP_S, SILENT_S = 0.2, 0.6


def named() -> bool:
    """Whether a close whose proofs answer takes every step under its name, and each proof that stays silent ends it at
    that step, so no later one runs."""
    if _closed("") != ("", list(STEPS)):
        return False
    for number, step in enumerate(STEPS[:-1]):
        refusal, taken = _closed(step)
        if f"{step} timed out" not in refusal or taken != list(STEPS[: number + 1]):
            return False
    return True


def _closed(silent: str) -> tuple[str, list[str]]:
    """What refused the close, and its steps that were said before they ran, while the silent one does not answer."""
    from scripts import review
    from scripts.swarm import after_save, cli, close_outcome, close_steps, done_gate, naming
    from scripts.swarm.store import AgentRecord, SwarmError

    agent = AgentRecord(naming.build("engineer", "a1b2c3", 1), "eng", TASK)
    row: dict[str, Any] = {"id": TASK, "kind": "code", "state": "claimed"}
    said, taken = io.StringIO(), list[str]()

    def answers(step: str, answer: Any) -> Callable[..., Any]:
        def asked(*_given: Any, **_named: Any) -> Any:
            if f"close: {step} " in (said.getvalue().splitlines() or [""])[-1]:
                taken.append(step)
            if step == silent:
                time.sleep(SILENT_S)
            return answer

        return asked

    with (
        patch.object(close_steps, "STEP_SECONDS", STEP_S),
        patch.object(cli, "_worker", return_value=agent),
        patch.object(cli, "LedgerClient", return_value=MagicMock(task=answers(READ, row))),
        patch.multiple(done_gate, require_local=MagicMock(), refuse=answers(LANDING, "")),
        patch.object(review, "require_done", answers(REVIEW, None)),
        patch.object(cli, "_require_shown", answers(SHOWN, None)),
        patch.object(close_outcome, "close", answers(SAVE, row)),
        patch.object(after_save, "done", return_value={}),
        redirect_stderr(said),
        redirect_stdout(io.StringIO()),
    ):
        try:
            cli.cmd_done(MagicMock(), Namespace(slug=SLUG, pr="", commit=COMMIT))
        except SwarmError as refused:
            return str(refused), taken
    return "", taken
