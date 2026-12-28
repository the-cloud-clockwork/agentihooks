"""Live check that the push check refuses a push that renames a function a test still patches by its name in text or
by one a loop builds, by test and name, and passes the push when the test patches that name in another module of the
same name."""

import subprocess
from contextlib import chdir, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from scripts.feature_checks.prepush_docs_words import SETTINGS

TOOL = "scripts/gates/tool.py"
OTHER = "scripts/other/tool.py"
TEST = "tests/test_probe.py"
HELD = "def _helper():\n    return 1\n"
PATCHED = (
    'from scripts.gates import tool\n\n\ndef test_probe(monkeypatch):\n    monkeypatch.setattr(tool, "_helper", 1)\n'
)
ELSEWHERE = PATCHED.replace("gates", "other") + "\n\ndef test_both():\n    from scripts.gates import tool\n"
LOOPED = (
    'def test_probe(monkeypatch):\n    for area, name in (("gates", "_helper"), ("other", "main")):\n'
    '        monkeypatch.setattr(f"scripts.{area}.tool.{name}", 1)\n'
)
COUNTED = "patched names: {} errors in 1 changed modules\n"
NAMED = f"::error::{TEST}:{{}} test_probe patches _helper of scripts.gates.tool, "


def _push(root: Path, files: dict[str, str]) -> None:
    settings = [part for setting in SETTINGS for part in ("-c", setting)]
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)
    for words in (["add", "."], ["commit", "-q", "-m", "probe"]):
        subprocess.run(["git", *settings, "-C", str(root), *words], check=True, capture_output=True, timeout=30)


def verdict(test: str) -> tuple[int, str] | None:
    """The exit code and the lines the push check answers to a push that renames the helper one of two modules of the
    same name holds while ``test`` stays, or None when it plans no such step. The hold counts as in force."""
    from scripts import ci_patched_names, ci_prepush

    with TemporaryDirectory() as folder, patch.object(ci_prepush, "_redis", return_value=None):
        root = Path(folder) / "repo"
        subprocess.run(["git", "init", "-q", "-b", "base", str(root)], check=True, capture_output=True, timeout=30)
        _push(root, {ci_prepush.PATCHED_GRADER: "", TOOL: HELD, OTHER: HELD, TEST: test})
        subprocess.run(["git", "-C", str(root), "switch", "-q", "-c", "new"], check=True, capture_output=True)
        _push(root, {TOOL: HELD.replace("_helper", "helper")})
        command = dict(ci_prepush.plan(root, "base", Path(folder))).get("patched names")
        if command is None:
            return None
        said = StringIO()
        with chdir(root), redirect_stdout(said):
            return ci_patched_names.main(command[3:]), said.getvalue()


def refuses() -> bool:
    """Whether the push is refused by test, line and name, also when a loop over text builds the name, and passes when the
    test patches the other module."""
    for line, test in ((5, PATCHED), (3, LOOPED)):
        refused = verdict(test)
        if refused is None or refused[0] != 1 or not refused[1].startswith(COUNTED.format(1) + NAMED.format(line)):
            return False
    return verdict(ELSEWHERE) == (0, COUNTED.format(0))
