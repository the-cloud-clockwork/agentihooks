"""Live check that the push check refuses a push with a test file that loads the MCP SDK while tests are collected, by
file and import, and passes the same test with the import inside it and the mark of the shared worker."""

import subprocess
from contextlib import chdir, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from scripts.feature_checks.prepush_docs_words import SETTINGS

TEST = "tests/test_probe.py"
SERVED = "scripts/served.py"
AT_TOP = "from scripts.served import reads\n\n\ndef test_probe():\n    assert reads\n"


def _push(root: Path, files: dict[str, str]) -> None:
    settings = [part for setting in SETTINGS for part in ("-c", setting)]
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)
    for words in (["add", "."], ["commit", "-q", "-m", "probe"]):
        subprocess.run(["git", *settings, "-C", str(root), *words], check=True, capture_output=True, timeout=30)


def verdict(text: str) -> tuple[int, str] | None:
    """The exit code and the lines the push check answers to a push that adds a test file of ``text``, or None when it
    plans no such step. The hold counts as in force."""
    from scripts import ci_prepush
    from scripts.ci_prepush import sdk_tests

    with TemporaryDirectory() as folder, patch.object(ci_prepush, "_redis", return_value=None):
        root = Path(folder) / "repo"
        subprocess.run(["git", "init", "-q", "-b", "base", str(root)], check=True, capture_output=True, timeout=30)
        _push(root, {ci_prepush.SDK_TESTS_GRADER: "", SERVED: "import mcp as reads\n"})
        subprocess.run(["git", "-C", str(root), "switch", "-q", "-c", "new"], check=True, capture_output=True)
        _push(root, {TEST: text})
        command = dict(ci_prepush.plan(root, "base", Path(folder))).get("test files that load the MCP SDK")
        if command is None:
            return None
        said = StringIO()
        with chdir(root), redirect_stdout(said):
            return sdk_tests.main(command[3:]), said.getvalue()


def refuses() -> bool:
    """Whether the test file that loads the SDK at its top is refused by file and import and the repaired one passes."""
    from scripts.ci_prepush.sdk_tests import MARK

    counted = "MCP SDK in tests: 1 files, {} problems\n"
    repair = f"import it inside the test and mark the test with {MARK}"
    refused = f"::error::{TEST}: scripts.served loads the MCP SDK while tests are collected; {repair}\n"
    inside = f"import pytest\n\n\n{MARK}\ndef test_probe():\n    from scripts.served import reads\n\n    assert reads\n"
    return verdict(AT_TOP) == (1, counted.format(1) + refused) and verdict(inside) == (0, counted.format(0))
