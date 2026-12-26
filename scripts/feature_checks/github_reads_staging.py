"""Live check that two threads that save one GitHub cache entry at once each move a whole file of their own, asked of
the installed read cache in a folder of its own."""

import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from typing import Any
from unittest.mock import patch

RUNS: tuple[dict[str, Any], ...] = ({"status": "queued"}, {"status": "in_progress", "name": "long " * 5_000})
STAGED_S = 10.0


def _run(path: Path) -> dict[str, Any]:
    """The run a file holds, or none of the saved ones when two writes tore the file."""
    try:
        return json.loads(path.read_text())["run"]
    except json.JSONDecodeError:
        return {}


def whole() -> bool:
    """Whether each of the two saves moved its own body and only the entry, one of them whole, is left."""
    from scripts.swarm import github_reads

    real, staged = os.replace, Barrier(len(RUNS), timeout=STAGED_S)
    moved: list[Any] = []
    with TemporaryDirectory() as folder:
        home = Path(folder)

        def replace(source: str | Path, destination: str | Path) -> None:
            if Path(destination).is_relative_to(home):
                staged.wait()
                moved.append(_run(Path(source)))
                staged.wait()
            real(source, destination)

        def save(found: dict[str, Any]) -> None:
            github_reads.run("probe", 0.0, lambda: found)

        with (
            patch.object(github_reads, "_agentihooks_home", lambda: home),
            patch.object(os, "replace", replace),
            ThreadPoolExecutor(len(RUNS)) as threads,
        ):
            for saving in [threads.submit(save, found) for found in RUNS]:
                saving.result()
        kept = [_run(path) for path in (home / "github-reads").iterdir()]
    return sorted(moved, key=len) == list(RUNS) and len(kept) == 1 and kept[0] in RUNS
