import os
import subprocess
from pathlib import Path
from typing import Any
from unittest.mock import patch

from scripts.ci_lab import lint_landing
from scripts.swarm import naming, publish
from scripts.swarm.store import SwarmError


def observes() -> bool:
    head, base = "a" * 40, "b" * 40
    branch = naming.plain(naming.build("engineer", "abcdef", 1))
    refs: dict[str, list[str]] = {"origin": [], "lab": []}
    commands: list[list[str]] = []
    grade: dict[str, Any] = {
        "repo": "github.com/example/repo",
        "head": head,
        "base": base,
        "grader": base,
        "checks": {"lint": {"status": "completed", "conclusion": "failure", "outcomes": {"unserved": 1}}},
    }

    def git(root: Path, *args: str) -> str:
        if args == ("rev-parse", "HEAD"):
            return head
        if args == ("remote", "get-url", "origin"):
            return "https://github.com/example/repo.git"
        if args == ("symbolic-ref", "--quiet", "--short", "HEAD"):
            return branch
        if args[0] == "ls-remote":
            return "\n".join(f"{head}\t{ref}" for ref in refs[args[2]])
        return "promotion"

    def push(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        commands.append(command)
        remote = "origin" if "origin" in command else "lab"
        refs[remote].append(command[-1].split(":", 1)[1])
        return subprocess.CompletedProcess(command, 0)

    with (
        patch.dict(os.environ, {"CI_LAB_URL": "https://lab-probe:8800"}),
        patch.object(lint_landing, "promoted", return_value=base),
        patch.object(lint_landing, "changed", return_value=["scripts/rule.py"]),
        patch.object(publish, "git", side_effect=git),
        patch.object(publish, "lab_grades", return_value=[grade]),
        patch.object(lint_landing.checkout, "carry", return_value=True),
        patch.object(lint_landing.git_https, "run", side_effect=push),
    ):
        for expected in ("pending", "pending", "unserved"):
            try:
                lint_landing.check(Path.cwd(), "probe")
            except SwarmError as exc:
                if expected not in str(exc) or "unserved" not in str(exc):
                    return False
            else:
                return False
    return commands == [
        ["git", "push", "origin", f"{head}:refs/heads/{branch}-1"],
        ["git", "push", "-o", f"base={base}", "lab", f"{head}:refs/grade/lint-landing/{base}/{head}-retry-1"],
        ["git", "push", "origin", f"{head}:refs/heads/{branch}-2"],
        ["git", "push", "-o", f"base={base}", "lab", f"{head}:refs/grade/lint-landing/{base}/{head}-retry-2"],
    ]
