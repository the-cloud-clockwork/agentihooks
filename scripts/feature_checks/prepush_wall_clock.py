"""Live check that the push check refuses a push with a test that asserts elapsed seconds without the wall clock mark, by
file, line and name, and passes the same test once it is marked."""

import subprocess
from contextlib import chdir, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from scripts.feature_checks.prepush_docs_words import SETTINGS

TEST = "tests/test_probe.py"
UNMARKED = "import time\n\n\ndef test_probe():\n    start = time.monotonic()\n    assert time.monotonic() - start < 1\n"
MARKED = "import pytest\n" + UNMARKED.replace("def test_probe", "@pytest.mark.wall_clock\ndef test_probe")
COUNTED = "Wall clock markers: 1 files, 1 elapsed bounds, {} problems\n"
REFUSED = (1, COUNTED.format(1) + f"::error::{TEST}:6: test_probe requires pytest.mark.wall_clock\n")
PASSED = (0, COUNTED.format(0))


def _push(root: Path, name: str, text: str) -> None:
    settings = [part for setting in SETTINGS for part in ("-c", setting)]
    (root / name).parent.mkdir(parents=True, exist_ok=True)
    (root / name).write_text(text)
    for words in (["add", "."], ["commit", "-q", "-m", "probe"]):
        subprocess.run(["git", *settings, "-C", str(root), *words], check=True, capture_output=True, timeout=30)


def verdict(text: str) -> tuple[int, str] | None:
    """The exit code and the lines the push check answers to a push that adds a test file of ``text``, or None when it
    plans no such step. The hold counts as in force."""
    from scripts import ci_prepush, ci_wall_clock

    with TemporaryDirectory() as folder, patch.object(ci_prepush, "_redis", return_value=None):
        root = Path(folder) / "repo"
        subprocess.run(["git", "init", "-q", "-b", "base", str(root)], check=True, capture_output=True, timeout=30)
        _push(root, ci_prepush.WALL_CLOCK_GRADER, "")
        subprocess.run(["git", "-C", str(root), "switch", "-q", "-c", "new"], check=True, capture_output=True)
        _push(root, TEST, text)
        command = dict(ci_prepush.plan(root, "base", Path(folder))).get("wall clock markers")
        if command is None:
            return None
        said = StringIO()
        with chdir(root), redirect_stdout(said):
            return ci_wall_clock.main(command[3:]), said.getvalue()


def refuses() -> bool:
    """Whether the unmarked test is refused by file, line and name and the marked one passes."""
    return verdict(UNMARKED) == REFUSED and verdict(MARKED) == PASSED
