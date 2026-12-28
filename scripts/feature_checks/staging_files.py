"""Live check that two threads that save one file at once each move a whole file of their own, asked of the installed
writers in a folder of their own."""

import os
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest.mock import patch

TEXTS = ("short", "long " * 5_000)
STAGED_S = 10.0


def _verdict(folder: Path, text: str) -> None:
    from scripts.gates.verdicts import Verdicts

    Verdicts("probe", "probe", folder).write("probe", "pass", text)


def _plan(folder: Path, text: str) -> None:
    from scripts.swarm import trace_plan

    trace_plan.save(folder, {"reason": text})


def _held(path: Path) -> list[str]:
    """The saved texts a file holds."""
    body = path.read_text()
    return [text for text in TEXTS if text in body]


def _whole(save: Callable[[Path, str], None]) -> bool:
    """Whether each of two saves moved its own text and only the saved file, with one of them, is left."""
    real, staged = os.replace, Barrier(len(TEXTS), timeout=STAGED_S)
    moved: list[list[str]] = []
    with TemporaryDirectory() as home:
        folder = Path(home)

        def replace(source: str | Path, destination: str | Path) -> None:
            if Path(destination).is_relative_to(folder):
                staged.wait()
                moved.append(_held(Path(source)))
                staged.wait()
            real(source, destination)

        with patch.object(os, "replace", replace), ThreadPoolExecutor(len(TEXTS)) as threads:
            savings = [threads.submit(save, folder, text) for text in TEXTS]
        if any(isinstance(saving.exception(), FileNotFoundError) for saving in savings):
            return False
        for saving in savings:
            saving.result()
        kept = [_held(path) for path in folder.rglob("*") if path.is_file()]
    return sorted(moved, key=str, reverse=True) == [[text] for text in TEXTS] and len(kept) == 1 and kept[0] in moved


def own_name() -> bool:
    """Whether the saves of a gate verdict and of a plan verdict each stage under a name of their own."""
    return _whole(_verdict) and _whole(_plan)
