import subprocess
from pathlib import Path
from typing import Any

from scripts import dep_manifest
from scripts.ci_lab.run_static import SHELL
from scripts.ci_lab.run_tests import _nodes


def direct(box: Any, argv: list[str], batch: list[str]) -> None:
    # ruleid: lab-test-argument-file
    box.run([*argv, *_nodes(batch)], 1, True)


def assigned(box: Any, argv: list[str], batch: list[str]) -> None:
    nodes = _nodes(batch)
    # ruleid: lab-test-argument-file
    box.run([*argv, *nodes], 1, True)


def inline(box: Any, argv: list[str], batch: list[str]) -> None:
    # ruleid: lab-test-argument-file
    box.run([*argv, *["tests/test_a.py::test_x", "tests/test_a.py::test_y"]], 1, True)
    # ruleid: lab-test-argument-file
    box.run([*argv, *[dep_manifest.node(test) for test in batch]], 1, True)
    # ruleid: lab-test-argument-file
    box.run([*argv, *(dep_manifest.node(test) for test in batch)], 1, True)
    # ruleid: lab-test-argument-file
    box.run([*argv, *batch], 1, True)
    # ruleid: lab-test-argument-file
    box.run(argv + [dep_manifest.node(test) for test in batch], 1, True)
    # ruleid: lab-test-argument-file
    box.run(argv + _nodes(batch), 1, True)
    command = [*argv, *batch]
    # ruleid: lab-test-argument-file
    box.run(command, 1, True)


def command_prefix(box: Any, step: str, args: list[str]) -> None:
    # ok: lab-test-argument-file
    box.run([*SHELL, step], 1)
    # ok: lab-test-argument-file
    subprocess.run(["git", *args], check=True)


def argument_file(box: Any, argv: list[str], batch: list[str], folder: Path) -> None:
    selection = folder / "selection.txt"
    selection.write_bytes("\n".join(_nodes(batch)).encode(errors="surrogateescape"))
    # ok: lab-test-argument-file
    box.run([*argv, f"@{selection}"], 1, True)
    # ok: lab-test-argument-file
    box.run(argv + [f"@{selection}"], 1, True)
    command = [*argv, f"@{selection}"]
    # ok: lab-test-argument-file
    box.run(command, 1, True)
