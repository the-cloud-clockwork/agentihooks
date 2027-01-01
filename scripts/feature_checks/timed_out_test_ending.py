"""Live check that a test which passes its time limit with a child still held ends with that child gone, on the installed
ending. It runs in a process and session of its own, with stand ins for pytest, which a session's machine may lack."""

import os
import subprocess
import sys
import time
from collections.abc import Callable
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

from scripts.feature_checks import loaded_modules

ROOT = Path(__file__).resolve().parents[2]
LIMIT_S, OUTLIVED_S, GIVE_UP_S = 1, 10, 50
RED = 1
HELD, OUTLIVED = "held", "outlived"
CHILD = f"import time; time.sleep({OUTLIVED_S}); print({OUTLIVED!r})"


def ended(root: Path = ROOT) -> bool:
    """Whether the worker of this tree ends red with its report, and its output closes before the held child speaks."""
    with TemporaryDirectory() as folder:
        try:
            done = subprocess.run(
                [sys.executable, "-m", __name__],
                cwd=root,
                env={"PATH": os.defpath, "CI_LEG_EVIDENCE": folder},
                capture_output=True,
                text=True,
                timeout=GIVE_UP_S,
            )
        except subprocess.TimeoutExpired:
            return False
        reports = [path.read_text() for path in Path(folder).glob("timeout-*.txt")]
    told = [f"Timeout: probe ran past its {LIMIT_S} second limit\n"]
    return (done.returncode, done.stdout, reports) == (RED, f"{HELD}\n", told)


def _hookimpl(**_: bool) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    def kept(hook: Callable[..., Any]) -> Callable[..., Any]:
        return hook

    return kept


def _timeout_timer(*_: object) -> None:
    os._exit(RED)


def _stand_ins() -> dict[str, Any]:
    return {
        "pytest": MagicMock(hookimpl=_hookimpl),
        "_pytest": MagicMock(),
        "_pytest.faulthandler": MagicMock(),
        "pytest_timeout": SimpleNamespace(timeout_timer=_timeout_timer),
    }


def worker() -> None:
    """Play one test that holds a child past its limit. The ending waits until the child is there."""
    os.setsid()
    held = Event()

    def get_plugin(_: str) -> None:
        held.wait(OUTLIVED_S)

    plugins = SimpleNamespace(get_plugin=get_plugin)
    config = SimpleNamespace(workerinput={"testrunuid": "probe", "workerid": "gw0"}, pluginmanager=plugins)
    with loaded_modules.lent(_stand_ins()):
        ending = import_module("scripts.ci_leg_evidence")
        item = SimpleNamespace(nodeid="probe", config=config)
        ending.pytest_timeout_set_timer(item, SimpleNamespace(timeout=LIMIT_S, method="thread"))
        with subprocess.Popen([sys.executable, "-c", CHILD]):
            print(HELD, flush=True)
            held.set()
            time.sleep(OUTLIVED_S)


if __name__ == "__main__":
    worker()
