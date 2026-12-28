"""Live check that a landing check leaves out the stages a clean rebase cannot change and runs every one of them once dev
changed a pushed file."""

import json
import subprocess
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch

from scripts.feature_checks.prepush_docs_words import SETTINGS

PUSHED = "scripts/mine.py"
OTHER = "scripts/other.py"
LINES = "".join(f"L{number} = {number}\n" for number in range(20))
PUSH = {PUSHED: f"MINE = 1\n{LINES}", "changelog.d/new.md": "### Fixed\n\n- Mine.\n", "feature-map.d/mine.json": "{}\n"}


def _git(root: Path, *words: str) -> None:
    settings = [part for setting in SETTINGS for part in ("-c", setting)]
    subprocess.run(["git", *settings, "-C", str(root), *words], check=True, capture_output=True, timeout=30)


def _commit(root: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "probe")


def _green(command: list[str], **options: Any) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(command, 0)


def reusable() -> frozenset[str]:
    """The stages a landing check may leave out."""
    from scripts import ci_prepush

    return frozenset({ci_prepush.SIZE_STEP, ci_prepush.COMMENT_STEP, ci_prepush.FRAGMENT_STEP, ci_prepush.ENTRY_STEP})


def again(theirs: str) -> frozenset[str]:
    """The stages of ``reusable`` a landing check runs again for a push that was green before dev gained a line at the
    end of ``theirs`` and the branch was rebased on it."""
    from scripts import ci_prepush

    graders = (ci_prepush.GRADER, ci_prepush.COMMENT_GRADER, ci_prepush.FRAGMENT_GRADER, ci_prepush.FEATURE_GRADER)
    base = {
        **dict.fromkeys(graders, ""),
        ci_prepush.ALLOWLIST: "{}\n",
        ci_prepush.FEATURE_MAP: json.dumps({"features": [], "fragments": True}),
        f"{ci_prepush.FRAGMENTS}/README.md": "Notes.\n",
        PUSHED: LINES,
        OTHER: LINES,
    }
    with (
        TemporaryDirectory() as folder,
        patch.object(ci_prepush, "_redis", return_value=None),
        redirect_stdout(StringIO()),
    ):
        root, grade = Path(folder) / "repo", Path(folder) / "grade"
        root.mkdir()
        grade.mkdir()
        _git(root, "init", "-q", "-b", "base")
        _commit(root, base)
        _git(root, "switch", "-q", "-c", "new")
        _commit(root, PUSH)
        gate: Any = ci_prepush
        gate.run(root, "base", _green)
        _git(root, "switch", "-q", "base")
        _commit(root, {theirs: f"{LINES}THEIRS = 1\n"})
        _git(root, "switch", "-q", "new")
        _git(root, "rebase", "-q", "base")
        planned = dict(ci_prepush.plan(root, "base", grade, landing=True))
    return reusable() & planned.keys()


def reuses() -> bool:
    """Whether a clean rebase leaves every reusable stage out and a changed pushed file runs them all."""
    return not again(OTHER) and again(PUSHED) == reusable()
