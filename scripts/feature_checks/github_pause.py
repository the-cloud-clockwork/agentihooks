"""Live check that the longer of two GitHub pauses saved at the same time stays, asked of the installed run waits in a
home of its own."""

import json
import os
from concurrent.futures import ThreadPoolExecutor
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from typing import Any
from unittest.mock import patch

SHORTER, LONGER = "core", "graphql"
SHORTER_WAITS_S = 0.3
STARTED_S = 10.0


def longer_stays() -> bool:
    """Whether the longer pause is the saved one after the shorter one, compared first, was held back to save last."""
    run_wait: Any = import_module("scripts.swarm.run_wait")
    now = run_wait._now()
    ends = {SHORTER: now + 60, LONGER: now + 3600}
    real, compared, longer_saved = os.replace, Event(), Event()

    def reset(_now: float, endpoint: str, _deadline: object) -> float:
        return ends[endpoint]

    with TemporaryDirectory() as folder:
        home = Path(folder)

        def replace(source: str | Path, destination: str | Path) -> None:
            if (
                Path(destination).is_relative_to(home)
                and json.loads(Path(source).read_text())["until"] == ends[SHORTER]
            ):
                compared.set()
                longer_saved.wait(SHORTER_WAITS_S)
            real(source, destination)

        def longer() -> None:
            compared.wait(STARTED_S)
            run_wait.hold(LONGER)
            longer_saved.set()

        with (
            patch.object(run_wait, "_backoff_home", lambda: home),
            patch.object(run_wait, "_quota_reset", reset),
            patch.object(os, "replace", replace),
            ThreadPoolExecutor(2) as threads,
        ):
            for holding in [threads.submit(run_wait.hold, SHORTER), threads.submit(longer)]:
                holding.result()
        saved = json.loads((home / "github-backoff.json").read_text())
    return saved == {"until": ends[LONGER]}
