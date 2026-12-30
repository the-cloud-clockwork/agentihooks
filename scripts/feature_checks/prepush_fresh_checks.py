"""Live check that a landing which changes a fresh session check is told while GitHub holds no green run of the test of
all of them, hears nothing once one is green, and that a push which changes no check asks nothing."""

import io
import json
import subprocess
import zipfile
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, cast
from unittest.mock import patch

SETTINGS = ("user.name=probe", "user.email=probe@example.invalid", "commit.gpgsign=false", "core.hooksPath=/dev/null")
REMOTE = "https://github.com/probe/probe.git"
TICK_PAGE = "docs/reference/tick-step-catalogue.md"
TICK_TEST = "tests/test_docs_tick.py"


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


def _answers(head: str, path: str) -> bytes:
    """What GitHub answers a read of ``path`` when ``head`` has a green run of the whole test, or no run without one."""
    from scripts.ci_prepush import fresh_checks_proof

    if "/workflows/" in path:
        run = {"id": 1, "head_sha": head, "html_url": "", "status": "completed", "conclusion": "success"}
        return json.dumps({"workflow_runs": [run][: bool(head)]}).encode()
    if not path.endswith("/zip"):
        return json.dumps({"artifacts": [{"id": 1, "expired": False}]}).encode()
    packed = io.BytesIO()
    with zipfile.ZipFile(packed, "w") as archive:
        archive.writestr("focused-leg-1.json", json.dumps({"paths": [fresh_checks_proof.TEST]}))
    return packed.getvalue()


def _missing(root: Path, head: str) -> bool:
    from scripts.ci_prepush import fresh_checks_proof

    with patch.object(fresh_checks_proof, "_read", side_effect=partial(_answers, head)):
        return bool(fresh_checks_proof.refusals(root, "base", "probe/probe", "new"))


def told() -> bool:
    """Whether a push asks about its fresh checks only when it changes one, the answer names a missing run and is
    silent on a green one, and a push that changes the tick page asks for the test of that page."""
    from scripts import ci_prepush
    from scripts.ci_prepush import fresh_checks_proof

    with TemporaryDirectory() as folder:
        root = Path(folder)
        _git(root, "init", "-q", "-b", "base")
        _commit(root, "A = 1\n")
        _git(root, "remote", "add", "origin", REMOTE)
        _git(root, "checkout", "-q", "-b", "new")
        _git(root, "commit", "-q", "--allow-empty", "-m", "no check")
        quiet = not cast(Any, ci_prepush)._fresh_checks_command(root, "base", "new")
        head = _commit(root, "A = 2\n")
        asked = bool(cast(Any, ci_prepush)._fresh_checks_command(root, "base", "new"))
        listed = fresh_checks_proof.needed(root, "base", [TICK_PAGE]) == [TICK_TEST]
        return quiet and asked and listed and _missing(root, "") and not _missing(root, head)


def refused() -> bool:
    from scripts.ci_prepush import fresh_checks_proof

    with TemporaryDirectory() as folder:
        root = Path(folder)
        _git(root, "init", "-q", "-b", "base")
        _commit(root, "A = 1\n")
        _git(root, "remote", "add", "origin", REMOTE)
        _git(root, "checkout", "-q", "-b", "new")
        head = _commit(root, "A = 2\n")
        argv = ["--base", "base", "--repository", "probe/probe", "--branch", "new", "--refuse"]
        codes: list[int] = []
        with patch.object(fresh_checks_proof, "keep"):
            for answer in (partial(_answers, ""), partial(_answers, head), OSError("GitHub unavailable")):
                with patch.object(fresh_checks_proof, "_read", side_effect=answer):
                    codes.append(fresh_checks_proof.main(argv, root))
        return codes == [fresh_checks_proof.REFUSED, 0, 1]
