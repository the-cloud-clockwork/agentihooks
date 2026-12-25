"""Live check that a landing which changes a fresh session check waits for the green run of the test of all of them: it
is refused while GitHub holds no run and goes once one is green, and a push of the branch itself plans no such step."""

import io
import json
import subprocess
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

SETTINGS = ("user.name=probe", "user.email=probe@example.invalid", "commit.gpgsign=false", "core.hooksPath=/dev/null")
STEP = "fresh session checks"
REMOTE = "https://github.com/probe/probe.git"


def _git(root: Path, *words: str) -> str:
    settings = [part for setting in SETTINGS for part in ("-c", setting)]
    command = ["git", *settings, "-C", str(root), *words]
    return subprocess.run(command, check=True, capture_output=True, text=True, timeout=30).stdout.strip()


def _commit(root: Path, register: str) -> str:
    from scripts import ci_prepush
    from scripts.ci_prepush import fresh_checks_proof

    for name, text in ((ci_prepush.FRESH_CHECKS_GRADER, ""), (fresh_checks_proof.CHECKS[0], register)):
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "probe")
    return _git(root, "rev-parse", "HEAD")


def _answers(path: str, head: str) -> bytes:
    """What GitHub answers a read of ``path`` when ``head`` has a green run of the whole test, or no run without one."""
    from scripts.ci_prepush import fresh_checks_proof

    if "/workflows/" in path:
        run = {"id": 1, "head_sha": head, "html_url": "", "status": "completed", "conclusion": "success"}
        return json.dumps({"workflow_runs": [run] if head else []}).encode()
    if not path.endswith("/zip"):
        return json.dumps({"artifacts": [{"id": 1, "expired": False}]}).encode()
    packed = io.BytesIO()
    with zipfile.ZipFile(packed, "w") as archive:
        archive.writestr("focused-leg-1.json", json.dumps({"paths": [fresh_checks_proof.TEST]}))
    return packed.getvalue()


def _refused(root: Path, head: str) -> bool:
    from scripts.ci_prepush import fresh_checks_proof

    with patch.object(fresh_checks_proof, "_read", side_effect=lambda path: _answers(path, head)):
        return bool(fresh_checks_proof.refusal(root, "base", "probe/probe", "new"))


def waits() -> bool:
    """Whether the step is planned for a landing alone, refuses without a run and passes on a green one. The hold counts
    as in force."""
    from scripts import ci_prepush

    with TemporaryDirectory() as folder, patch.object(ci_prepush, "_redis", return_value=None):
        root = Path(folder) / "repo"
        root.mkdir()
        _git(root, "init", "-q", "-b", "base")
        _commit(root, "A = 1\n")
        _git(root, "remote", "add", "origin", REMOTE)
        _git(root, "checkout", "-q", "-b", "new")
        head = _commit(root, "A = 2\n")
        landing, push = (
            STEP in dict(ci_prepush.plan(root, "base", Path(folder), landing=landing)) for landing in (True, False)
        )
        return landing and not push and _refused(root, "") and not _refused(root, head)
