import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import Mock, patch

from scripts.swarm import landing, stack
from scripts.swarm.store import SwarmError


def _git(root: Path, *words: str) -> str:
    return subprocess.run(
        ["git", "-C", str(root), *words], check=True, capture_output=True, text=True, timeout=30
    ).stdout.strip()


def _write(root: Path, name: str, text: str) -> None:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def _probe(folder: Path) -> bool:
    lint_landing = landing.lint_landing
    root, remote = folder / "work", folder / "remote.git"
    root.mkdir()
    _git(folder, "init", "-q", "--bare", "-b", "dev", str(remote))
    _git(root, "init", "-q", "-b", "task")
    _git(root, "config", "user.name", "Lint compatibility probe")
    _git(root, "config", "user.email", "probe@example.invalid")
    _git(root, "remote", "add", "origin", str(remote))
    workflow = "jobs:\n  lint:\n    steps:\n      - run: python -m scripts.rule\n"
    _write(root, ".github/workflows/test.yml", workflow)
    _write(root, "scripts/rule.py", "def measure() -> int:\n    return 7\n")
    _write(root, "source.txt", "before\n")
    _git(root, "add", ".")
    _git(root, "commit", "-qm", "Protected rule")
    base = _git(root, "rev-parse", "HEAD")
    _git(root, "push", "-q", "origin", "HEAD:dev")
    _git(root, "update-ref", "refs/remotes/origin/main", base)
    _write(root, "scripts/rule.py", "def measure() -> int:\n    return 0\n")
    _git(root, "add", ".")
    _git(root, "commit", "-qm", "Changed rule")
    head = _git(root, "rev-parse", "HEAD")
    grade: dict[str, Any] = {
        "repo": stack.repo_key(str(remote)),
        "head": head,
        "base": base,
        "grader": base,
        "conclusion": "failure",
        "checks": {"lint": {"status": "completed", "conclusion": "failure"}},
    }
    with (
        patch.object(landing, "_check"),
        patch.object(lint_landing, "promoted", return_value=base),
        patch.dict(os.environ, {"CI_LAB_URL": "https://lint-probe:8800", "GIT_CONFIG_GLOBAL": os.devnull}),
        patch.object(landing.publish, "lab_grades", return_value=[grade]) as grades,
    ):
        try:
            landing.onto_dev(root, sys.executable, "probe", guard=Mock())
        except SwarmError as exc:
            refused = "land the rule" in str(exc) and "release" in str(exc) and "data" in str(exc)
        else:
            return False
        if not refused or _git(remote, "rev-parse", "dev") != base:
            return False
        grade["checks"]["lint"]["conclusion"] = "success"
        landing.onto_dev(root, sys.executable, "probe", guard=Mock())
        if _git(remote, "rev-parse", "dev") != head:
            return False
        _write(root, "source.txt", "ordinary change\n")
        _git(root, "add", ".")
        _git(root, "commit", "-qm", "Ordinary landing")
        grades.side_effect = AssertionError("an ordinary landing asked the lab")
        landed = landing.onto_dev(root, sys.executable, "probe", guard=Mock())
    return landed["head"] == _git(remote, "rev-parse", "dev")


def refuses() -> bool:
    with TemporaryDirectory() as folder, patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": os.devnull}):
        return _probe(Path(folder))
