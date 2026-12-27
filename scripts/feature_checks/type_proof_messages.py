"""Live check that the type gate's grade against a base prints the checker's message and line of a planted error."""

import contextlib
import io
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch

SOURCE = "hooks/planted.py"


def _checked(head: Path, _files: list[str]) -> list[dict[str, Any]]:
    """The report of a checker that finds one error on the second line of the planted source."""
    place = {"start": {"line": 1}}
    return [{"file": str(head / SOURCE), "severity": "error", "message": "Wrong type", "range": place}]


def printed() -> bool:
    """Whether the loaded gate refuses a head with one new error and prints that error's message with its line."""
    from scripts import type_gate

    out = io.StringIO()
    with TemporaryDirectory() as folder:
        base, head = Path(folder, "base"), Path(folder, "head")
        for tree in (base, head):
            (tree / "hooks").mkdir(parents=True)
            (tree / "tests").mkdir()
            (tree / type_gate.BASELINE).write_text("{}")
        (head / SOURCE).write_text("first = 1\nsecond = 2\n")
        with (
            patch.dict(os.environ, {"XDG_CACHE_HOME": folder}),
            patch.object(type_gate, "_basedpyright_version", lambda: type_gate.BASEDPYRIGHT_VERSION),
            patch.object(type_gate, "config_errors", lambda _head: []),
            patch.object(type_gate, "_check", _checked),
            contextlib.redirect_stdout(out),
        ):
            code = type_gate.main(["--base", str(base), "--head", str(head)])
    return code == 1 and f"{SOURCE}:2: Wrong type" in out.getvalue().splitlines()
