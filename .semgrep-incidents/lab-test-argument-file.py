from pathlib import Path
from typing import Any

from scripts.ci_lab.run_tests import _nodes


def direct(box: Any, argv: list[str], batch: list[str]) -> None:
    # ruleid: lab-test-argument-file
    box.run([*argv, *_nodes(batch)], 1, True)


def assigned(box: Any, argv: list[str], batch: list[str]) -> None:
    nodes = _nodes(batch)
    # ruleid: lab-test-argument-file
    box.run([*argv, *nodes], 1, True)


def argument_file(box: Any, argv: list[str], batch: list[str], folder: Path) -> None:
    selection = folder / "selection.txt"
    selection.write_text("\n".join(_nodes(batch)))
    # ok: lab-test-argument-file
    box.run([*argv, f"@{selection}"], 1, True)
