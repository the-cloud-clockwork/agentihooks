"""Live check that the recorder of what each test reads takes a start that hands on the environment object itself, and
that the doctrine tools ask whose home to read at each call. No process starts and no home is read."""

import ast
import os
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from scripts.feature_checks import loaded_modules, shipped_file

RECORDER, PLACED = "tests/dep_inputs.py", "child_destination"
HINT = "AGENTIHOOKS_PROBE_LOG"
CHILDREN = Path("children")
SHARED, OWN = CHILDREN / "shared", CHILDREN / "own"
HOMES = ("/probe/first", "/probe/second")
SERVER_ONLY = ("anyio", "anyio.to_thread")


def both() -> bool:
    return _recorder_takes_the_object() and _each_call_asks()


def _placed() -> Callable[..., Path]:
    """The recorder's choice of a log for a started process, without the test packages its module loads."""
    tree = ast.parse(shipped_file.kept(RECORDER))
    found = [node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name == PLACED]
    space: dict[str, Any] = {"os": os, "Path": Path}
    exec(compile(ast.Module(body=[*found], type_ignores=[]), RECORDER, "exec"), space)
    return space[PLACED]


def _recorder_takes_the_object() -> bool:
    """Whether a start that hands on the environment gets the shared log, and the one the environment names if any."""
    placed, recorder = _placed(), SimpleNamespace(child_log=SHARED, children=CHILDREN, hint=HINT)
    with patch.dict(os.environ):
        os.environ.pop(HINT, None)
        try:
            unnamed = placed(recorder, "os.posix_spawn", (os.environ,))
        except TypeError:
            return False
        os.environ[HINT] = str(OWN)
        return (unnamed, placed(recorder, "os.posix_spawn", (os.environ,))) == (SHARED, OWN)


def _each_call_asks() -> bool:
    """Whether two calls in a row are each answered from the home of the one who calls then."""
    with loaded_modules.lent(loaded_modules.absent(SERVER_ONLY)):
        from hooks.mcp import _library, doctrine

        asked: list[str] = []

        def read(root: Path) -> dict[str, Any]:
            asked.append(str(root))
            return {}

        with patch.object(_library.Library, "notice", return_value={}):
            for home in HOMES:
                with patch.object(_library, "caller_root", return_value=Path(home)):
                    doctrine.answer("", read)
    return tuple(asked) == HOMES
