"""Live check that the push check compares the feature map with the one main last released: a push that rewrites the
bytes of an entry without changing it is refused by the entry's name, and a push that edits an entry passes."""

import json
import subprocess
import sys
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

SETTINGS = ("user.name=probe", "user.email=probe@example.invalid", "commit.gpgsign=false", "core.hooksPath=/dev/null")
ENTRY = {
    "id": "probe",
    "origin": "inventory",
    "behaviour": "It works.",
    "seam": "probe",
    "tests": ["tests/test_probe.py::test_probe"],
}
HELD = json.dumps({"features": [ENTRY]})
REFUSED = "feature map serialization churn in unchanged entries: ['probe']"


def _git(root: Path, *words: str) -> str:
    settings = [part for setting in SETTINGS for part in ("-c", setting)]
    command = ["git", *settings, "-C", str(root), *words]
    return subprocess.run(command, check=True, capture_output=True, text=True, timeout=30).stdout.strip()


def _commit(root: Path, feature_map: str) -> str:
    (root / "feature-map.json").write_text(feature_map)
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "probe")
    return _git(root, "rev-parse", "HEAD")


def verdict(pushed: str) -> str:
    """What the comparison answers to a push of the map ``pushed`` over the released one: its refusal, nothing when it
    passes, or ``no step`` when the push check plans no comparison. The hold counts as in force."""
    from scripts import ci_prepush, feature_map

    with TemporaryDirectory() as folder, patch.object(ci_prepush, "_redis", return_value=None):
        root = Path(folder) / "repo"
        (root / ci_prepush.FEATURE_GRADER).parent.mkdir(parents=True)
        (root / ci_prepush.FEATURE_GRADER).touch()
        _git(root, "init", "-q", "-b", "base")
        graded = _commit(root, HELD)
        main = _git(root, "commit-tree", "HEAD^{tree}", "-m", f"Promote\n\nGraded dev revision: {graded}")
        _git(root, "update-ref", f"refs/remotes/{ci_prepush.RELEASED}", main)
        _git(root, "checkout", "-q", "-b", "new")
        _commit(root, pushed)
        step = dict(ci_prepush.plan(root, "base", Path(folder))).get("released feature map")
        if step is None:
            return "no step"
        with patch.object(sys, "argv", step[2:]), redirect_stdout(StringIO()):
            try:
                feature_map.main()
            except ValueError as refusal:
                return str(refusal)
    return ""


def compares() -> bool:
    """Whether the rewritten entry is refused by name and the edited one passes."""
    rewritten, edited = HELD.replace("works", "w\\u006frks"), HELD.replace("works", "works well")
    return verdict(rewritten) == REFUSED and verdict(edited) == ""
