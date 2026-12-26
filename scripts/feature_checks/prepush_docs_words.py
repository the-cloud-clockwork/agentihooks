"""Live check that the push check refuses a push with a refused word in a changelog line, naming file, line and rule,
and passes a push whose line is clean."""

import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

SETTINGS = ("user.name=probe", "user.email=probe@example.invalid", "commit.gpgsign=false", "core.hooksPath=/dev/null")
PAGE = "changelog.d/probe.md"
PLANTED = "### Fixed\n\n- The job reaches buildbox.lan sooner.\n"
CLEAN = PLANTED.replace("buildbox.lan", "its host")
REFUSED = (1, f"{PAGE}:3: private-host\n")


def _commit(root: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "probe")


def _git(root: Path, *words: str) -> None:
    settings = [part for setting in SETTINGS for part in ("-c", setting)]
    subprocess.run(["git", *settings, "-C", str(root), *words], check=True, capture_output=True, timeout=30)


def verdict(line: str) -> tuple[int, str] | None:
    """The exit code and the hits the push check answers to a changelog page ``line``, or None when it plans no such
    step. The hold counts as in force."""
    from scripts import ci_prepush, docs_sanity

    with TemporaryDirectory() as folder, patch.object(ci_prepush, "_redis", return_value=None):
        root = Path(folder) / "repo"
        root.mkdir()
        _git(root, "init", "-q", "-b", "base")
        scanner = Path(docs_sanity.__file__).read_text()
        _commit(root, {ci_prepush.WORDS_GRADER: scanner, ci_prepush.WORDS_BASELINE: "{}"})
        _git(root, "switch", "-q", "-c", "new")
        _commit(root, {PAGE: line})
        command = dict(ci_prepush.plan(root, "base", Path(folder))).get("public page words")
        if command is None:
            return None
        done = subprocess.run(command, cwd=root, capture_output=True, text=True, timeout=30)
        return done.returncode, done.stdout


def refuses() -> bool:
    """Whether the planted word is refused by file, line and rule and the clean line passes."""
    return verdict(PLANTED) == REFUSED and verdict(CLEAN) == (0, "")
