"""Live check that the installed mutation runner of the CI lab traces statistics batches side by side and stores the
records of batches in turn, played with made up tests in a process of its own, since the runner forks."""

import importlib
import json
import subprocess
import sys
import time
from collections.abc import Sequence
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import MagicMock, patch

from scripts.feature_checks import loaded_modules

FILES = ("tests/test_one.py", "tests/test_two.py", "tests/test_three.py")
FUNCTION = "scripts.probe.x_probe"
TEST_ONLY = {
    "pytest": ("pytest",),
    "mutmut": ("mutmut", "mutmut.utils", "mutmut.utils.format_utils", "scripts.ci_mutation.selection"),
}
MEETING_SECONDS = 10.0


def _records(runner: Any, folder: Path, lanes: int) -> tuple[list[Any], dict[str, Any], bool]:
    """Trace each file as a batch of its own at most lanes at a time; return the records in their order, the ones the
    folder keeps and whether two batches ran at once."""
    tree, cache, began = folder / "tree", folder / f"cache{lanes}", folder / f"began{lanes}"
    began.mkdir()

    def trace(_tree: Path, _options: Sequence[str], chosen: list[str]) -> list[dict[str, Any]]:
        """Play one batch, which waits for a second one to begin before it ends."""
        (began / Path(chosen[0]).name).touch()
        until = time.monotonic() + MEETING_SECONDS
        while lanes > 1 and len(list(began.iterdir())) < 2 and time.monotonic() < until:
            time.sleep(0.01)
        met = lanes > 1 and time.monotonic() < until
        if met:
            (folder / "met").touch()
        tests = [f"{path}::test_probe" for path in chosen]
        return [{"status": 0, "tests": {FUNCTION: tests}, "durations": dict.fromkeys(tests, 0.1), "cpu": 0.1}]

    with patch.object(runner, "collect", trace), patch.object(runner, "BATCH", 1), patch.object(runner, "LANES", lanes):
        answered = runner.stats(tree, cache, FILES, [], tree)
    kept = {path.name: json.loads(path.read_text()) for path in cache.glob("*.json")}
    return answered, kept, (folder / "met").exists()


def played() -> bool:
    """Whether batches run at once at the installed number of lanes and leave what batches in turn leave."""
    missing = {name: MagicMock() for root, names in TEST_ONLY.items() if not find_spec(root) for name in names}
    with TemporaryDirectory() as name, loaded_modules.lent(missing):
        runner: Any = importlib.import_module("scripts.ci_lab.run_mutation")
        folder = Path(name)
        for path in FILES:
            (folder / "tree" / path).parent.mkdir(parents=True, exist_ok=True)
            (folder / "tree" / path).write_text("def test_probe():\n    pass\n")
        subprocess.run(["git", "init", "-q", str(folder / "tree")], check=True)
        subprocess.run(["git", "-C", str(folder / "tree"), "add", "."], check=True)
        in_turn = _records(runner, folder, 1)
        beside = _records(runner, folder, runner.LANES) if runner.LANES > 1 else in_turn
    return beside[2] and len(beside[1]) == len(FILES) and beside[:2] == in_turn[:2]


def side_by_side() -> bool:
    """Whether the play passes in a Python of its own that finds the modules this one does."""
    code = f"import sys; sys.path[:] = {sys.path!r}; from {__name__} import played; sys.exit(not played())"
    return subprocess.run([sys.executable, "-c", code], capture_output=True, timeout=60).returncode == 0
