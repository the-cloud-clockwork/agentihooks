"""Live check that the profile of a tick step counts the calls of the step and none of a thread that is busy beside it,
asked of the installed timing with its line read here."""

import io
import json
import os
import threading
import time
from collections.abc import Generator
from contextlib import contextmanager, redirect_stderr
from unittest.mock import patch

STEP, CALLS = "probe step", 3
LIMIT_S = 10.0


def _counted() -> None:
    time.sleep(0.002)


def _beside() -> None:
    pass


@contextmanager
def _busy() -> Generator[threading.Event]:
    """A thread that calls ``_beside`` until the block ends; the event is set again after each round of calls."""
    stop, turned = threading.Event(), threading.Event()

    def work() -> None:
        while not stop.is_set():
            _beside()
            turned.set()

    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    try:
        yield turned
    finally:
        stop.set()
        thread.join(LIMIT_S)


def own() -> bool:
    """Whether the line names the three calls of the step while the other thread kept calling, and not that thread."""
    from scripts.swarm import timing

    said = io.StringIO()
    with _busy() as turned:

        def work() -> bool:
            for _ in range(CALLS):
                _counted()
            turned.clear()
            return turned.wait(LIMIT_S)

        with patch.dict(os.environ, {timing.PROFILE_STEPS_ENV: STEP}), redirect_stderr(said):
            ran_beside = timing.within(LIMIT_S, work, name=STEP)
    (named,) = [json.loads(line) for line in said.getvalue().splitlines() if STEP in line]
    shown = [entry.split(" callers: ")[0] for part in ("top_cumulative", "top_own") for entry in named[part]]
    counted = any(f"({_counted.__name__}) calls={CALLS} " in entry for entry in shown)
    return ran_beside and counted and not any(f"({_beside.__name__})" in entry for entry in shown)
