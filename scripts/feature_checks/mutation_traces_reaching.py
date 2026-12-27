"""Live check that the installed mutation planner picks only the test that reaches a changed function when a coverage
record names it, also beside a changed shared input, and the whole test file when no record is there. It runs git on a
folder it makes itself and needs no network and no test package."""

import os
import subprocess
from importlib import import_module
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import Mock, patch

from scripts.feature_checks import loaded_modules

SECONDS = 30
AUTHOR = ("-c", "user.name=probe", "-c", "user.email=probe@example.invalid", "-c", "commit.gpgsign=false")
TEST_ONLY = ("pytest", "mutmut", "mutmut.utils", "mutmut.utils.format_utils", "mutmut.mutation", "mutmut.mutation.data")
SOURCE = "scripts/core.py"
TESTS = "tests/test_core.py"
FILES = {
    SOURCE: "def near(value):\n    return value + 1\n\n\ndef far(value):\n    return value - 1\n",
    TESTS: "from scripts import core\n\n\ndef test_near():\n    core.near(1)\n\n\ndef test_far():\n    core.far(1)\n",
    "pyproject.toml": "# recorded\n",
}
EDITED = {SOURCE: FILES[SOURCE].replace("value + 1", "value + 2"), "pyproject.toml": "# edited\n"}


def _commit(repo: Path, files: dict[str, str]) -> str:
    for path, text in files.items():
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text(text)
    for args in (("add", "--all"), ("commit", "--quiet", "--message", "probe"), ("rev-parse", "HEAD")):
        done = subprocess.run(
            ["git", "-C", str(repo), *AUTHOR, *args], check=True, capture_output=True, text=True, timeout=SECONDS
        )
    return done.stdout.strip()


def _uncounted(_root: Path, _path: str, _lines: set[int]) -> int:
    return 0


def _selected(repo: Path, record: dict[str, Any] | None) -> dict[str, list[str]]:
    plan = import_module("scripts.ci_mutation.plan")
    selection: dict[str, list[str]] = {}
    plan.estimate(repo, {SOURCE: {2}}, selection, record, count=_uncounted)
    return selection


def picked() -> bool:
    """Whether the plan names the one reaching test with a record and the whole test file without one."""
    environ = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
    missing: dict[str, Any] = (
        {} if find_spec("pytest") and find_spec("mutmut") else {name: Mock() for name in TEST_ONLY}
    )
    with (
        TemporaryDirectory() as made,
        patch.dict(os.environ, environ, clear=True),
        loaded_modules.lent(missing),
    ):
        repo = Path(made)
        subprocess.run(["git", "init", "--quiet", made], check=True, capture_output=True, timeout=SECONDS)
        record: dict[str, Any] = {
            "version": 2,
            "commit": _commit(repo, FILES),
            "units": [f"{SOURCE}::near", f"{SOURCE}::far"],
            "tests": {f"{TESTS}::test_near": {"units": [0]}, f"{TESTS}::test_far": {"units": [1]}},
            "lines": {f"{TESTS}::test_near": {SOURCE: [2]}, f"{TESTS}::test_far": {SOURCE: [6]}},
        }
        _commit(repo, EDITED)
        with_record, without = _selected(repo, record), _selected(repo, None)
    return with_record == {SOURCE: [f"{TESTS}::test_near"]} and without == {SOURCE: [TESTS]}
