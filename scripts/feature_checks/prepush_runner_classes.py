"""Live check that the push check refuses a push which puts a global environment into the protected executor, by the
words of the runner policy, and passes a push that leaves the executor as the policy wants it."""

import subprocess
from contextlib import chdir, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from scripts.feature_checks.prepush_docs_words import SETTINGS

ROOT = Path(__file__).resolve().parents[2]
BROKEN = '\nenv:\n  PROBE: "false"\non:\n'
KEPT = "\n\non:\n"
REFUSED = "/execute: only the protected executor job takes its runner from admission\n"


def _push(root: Path, files: dict[str, str]) -> None:
    settings = [part for setting in SETTINGS for part in ("-c", setting)]
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)
    for words in (["add", "."], ["commit", "-q", "-m", "probe"]):
        subprocess.run(["git", *settings, "-C", str(root), *words], check=True, capture_output=True, timeout=30)


def verdict(trigger: str) -> tuple[int, str] | None:
    """The exit code and the lines the push check answers to a push that writes ``trigger`` where the protected executor
    starts its events, or None when it plans no such step. The hold counts as in force."""
    from scripts import ci_prepush, ci_runner_classes
    from scripts.ci_runner_trust import EXECUTOR_FILE

    executor = f".github/workflows/{EXECUTOR_FILE}"
    held = [path for path in (ROOT / executor).parent.iterdir() if path.is_file()]
    held += [ROOT / ci_runner_classes.TABLE, ROOT / ci_runner_classes.REASONS]
    files = {path.relative_to(ROOT).as_posix(): path.read_text() for path in held}
    with TemporaryDirectory() as folder, patch.object(ci_prepush, "_redis", return_value=None):
        root = Path(folder) / "repo"
        subprocess.run(["git", "init", "-q", "-b", "base", str(root)], check=True, capture_output=True, timeout=30)
        _push(root, {**files, ci_prepush.RUNNER_CLASSES_GRADER: ""})
        subprocess.run(["git", "-C", str(root), "switch", "-q", "-c", "new"], check=True, capture_output=True)
        _push(root, {executor: files[executor].replace("\non:\n", trigger, 1)})
        command = dict(ci_prepush.plan(root, "base", Path(folder))).get("runner policy")
        if command is None:
            return None
        said = StringIO()
        with chdir(root), redirect_stdout(said):
            return ci_runner_classes.main(command[3:]), said.getvalue()


def refuses() -> bool:
    """Whether the global environment is refused in the policy's words and the executor without it passes."""
    broken, kept = verdict(BROKEN), verdict(KEPT)
    return broken is not None and broken[0] == 1 and REFUSED in broken[1] and kept is not None and kept[0] == 0
