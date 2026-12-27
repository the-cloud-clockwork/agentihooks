"""Live check that the push check refuses a push that removes a function the list of allowed dead code still counts, by
name and with the command that writes the list anew, and passes a push that removes a used one."""

import json
import subprocess
from contextlib import chdir, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from scripts.feature_checks.prepush_docs_words import SETTINGS

TOOL = "scripts/tool.py"
USED = "def used():\n    return 1\n\n\nprint(used())\n"
LOST = "def lost():\n    return 2\n"


def _push(root: Path, files: dict[str, str]) -> None:
    settings = [part for setting in SETTINGS for part in ("-c", setting)]
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)
    for words in (["add", "."], ["commit", "-q", "-m", "probe"]):
        subprocess.run(["git", *settings, "-C", str(root), *words], check=True, capture_output=True, timeout=30)


def verdict(text: str) -> tuple[int, str] | None:
    """The exit code and the lines the push check answers to a push that leaves ``text`` of a file with one used and one
    listed function, or None when it plans no such step. The hold counts as in force."""
    from scripts import ci_prepush
    from scripts.ci_prepush import dead_names

    with TemporaryDirectory() as folder, patch.object(ci_prepush, "_redis", return_value=None):
        root = Path(folder) / "repo"
        subprocess.run(["git", "init", "-q", "-b", "base", str(root)], check=True, capture_output=True, timeout=30)
        listed = {ci_prepush.DEAD_NAMES_LIST: json.dumps({TOOL: 1}), ci_prepush.DEAD_NAMES_GRADER: ""}
        _push(root, {TOOL: USED + LOST, **listed})
        subprocess.run(["git", "-C", str(root), "switch", "-q", "-c", "new"], check=True, capture_output=True)
        _push(root, {TOOL: text})
        command = dict(ci_prepush.plan(root, "base", Path(folder))).get("dead code list")
        if command is None:
            return None
        said = StringIO()
        with chdir(root), redirect_stdout(said):
            return dead_names.main(command[3:]), said.getvalue()


def refuses() -> bool:
    """Whether the push without the listed function is refused by its name and with the command, and the push without the
    used one passes."""
    from scripts.ci_prepush import dead_names

    refused, passed = verdict(USED), verdict(LOST)
    if refused is None or passed is None:
        return False
    named = f"::error::{TOOL} no longer defines lost, " in refused[1] and refused[1].endswith(f"{dead_names.WRITE}\n")
    return refused[0] == 1 and named and passed[0] == 0
