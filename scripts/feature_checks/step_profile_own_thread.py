"""Live check that the profile of a tick step counts the calls of the step and none of a thread that works beside it,
asked of the installed timing with its line read here."""

import io
import json
import os
import threading
import time
from contextlib import redirect_stderr
from unittest.mock import patch

STEP, CALLS = "probe step", 3
LIMIT_S = 5.0


def _counted() -> None:
    time.sleep(0.002)


def _beside() -> None:
    time.sleep(0.002)


def own() -> bool:
    """Whether the line names the three calls of the step and not the call another thread made while the step ran."""
    from scripts.swarm import timing

    begun, answered = threading.Event(), threading.Event()

    def other() -> None:
        if begun.wait(LIMIT_S):
            _beside()
            answered.set()

    def work() -> bool:
        for _ in range(CALLS):
            _counted()
        begun.set()
        return answered.wait(LIMIT_S)

    said = io.StringIO()
    thread = threading.Thread(target=other, daemon=True)
    thread.start()
    with patch.dict(os.environ, {timing.PROFILE_STEPS_ENV: STEP}), redirect_stderr(said):
        ran_beside = timing.within(2 * LIMIT_S, work, name=STEP)
    thread.join(LIMIT_S)
    (named,) = [json.loads(line) for line in said.getvalue().splitlines() if STEP in line]
    shown = [entry.split(" callers: ")[0] for part in ("top_cumulative", "top_own") for entry in named[part]]
    counted = any(f"({_counted.__name__}) calls={CALLS} " in entry for entry in shown)
    return ran_beside and counted and not any(f"({_beside.__name__})" in entry for entry in shown)
