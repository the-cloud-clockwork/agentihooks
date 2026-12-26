"""Live check that the push check refuses a push with a refused word in a changelog line, naming file, line and rule,
and a push that leaves a word baseline number above the held words of a page it touches, naming the number to lower. A
clean line and a lowered number pass."""

import json
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

SETTINGS = ("user.name=probe", "user.email=probe@example.invalid", "commit.gpgsign=false", "core.hooksPath=/dev/null")
PAGE = "changelog.d/probe.md"
PLANTED = "### Fixed\n\n- The job reaches buildbox.lan sooner.\n"
CLEAN = PLANTED.replace("buildbox.lan", "its host")
REFUSED = (1, f"{PAGE}:3: private-host\n")
WORD = "an" + "ton\n"
STALE = (1, f"{PAGE}: lab-name: lower 2 to 1\n")


def _commit(root: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "probe")


def _git(root: Path, *words: str) -> None:
    settings = [part for setting in SETTINGS for part in ("-c", setting)]
    subprocess.run(["git", *settings, "-C", str(root), *words], check=True, capture_output=True, timeout=30)


def _answer(step: str, base: dict[str, str], push: dict[str, str]) -> tuple[int, str] | None:
    """The exit code and the lines the named step of the push check answers to ``push`` on top of ``base``, or None when
    it plans no such step. The hold counts as in force."""
    from scripts import ci_prepush, docs_sanity

    with TemporaryDirectory() as folder, patch.object(ci_prepush, "_redis", return_value=None):
        root = Path(folder) / "repo"
        root.mkdir()
        _git(root, "init", "-q", "-b", "base")
        scanner = Path(docs_sanity.__file__).read_text()
        _commit(root, {ci_prepush.WORDS_GRADER: scanner, ci_prepush.WORDS_BASELINE: "{}", **base})
        _git(root, "switch", "-q", "-c", "new")
        _commit(root, push)
        command = dict(ci_prepush.plan(root, "base", Path(folder))).get(step)
        if command is None:
            return None
        done = subprocess.run(command, cwd=root, capture_output=True, text=True, timeout=30)
        return done.returncode, done.stdout


def verdict(line: str) -> tuple[int, str] | None:
    """What the push check answers to a changelog page ``line``."""
    return _answer("public page words", {}, {PAGE: line})


def lowered(number: int) -> tuple[int, str] | None:
    """What the push check answers when one of two held words leaves a page and the baseline of the push says
    ``number``."""
    from scripts import ci_prepush

    base = {PAGE: WORD * 2, ci_prepush.WORDS_BASELINE: json.dumps({PAGE: {"lab-name": 2}})}
    push = {PAGE: WORD, ci_prepush.WORDS_BASELINE: json.dumps({PAGE: {"lab-name": number}})}
    return _answer("public page baseline", base, push)


def refuses_words() -> bool:
    """Whether the planted word is refused by file, line and rule and the clean line passes."""
    return verdict(PLANTED) == REFUSED and verdict(CLEAN) == (0, "")


def compares_numbers() -> bool:
    """Whether a number above the held words of a touched page is refused and named and the lowered one passes."""
    return lowered(2) == STALE and lowered(1) == (0, "")


def refuses() -> bool:
    """Whether the push check refuses both a planted word and a baseline number a touched page no longer needs."""
    return refuses_words() and compares_numbers()
