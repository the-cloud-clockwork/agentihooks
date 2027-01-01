import os
from pathlib import Path
from typing import Any
from unittest.mock import patch

from scripts.ci_lab import lint_landing
from scripts.swarm import publish
from scripts.swarm.store import SwarmError


def observes() -> bool:
    head, base = "a" * 40, "b" * 40
    url = f"https://scheduler-probe:9108/grades/{head}"
    grade: dict[str, Any] = {
        "repo": "github.com/example/repo",
        "head": head,
        "base": base,
        "grader": base,
        "checks": {"lint": {"status": "completed", "conclusion": "failure"}},
    }
    with (
        patch.dict(
            os.environ,
            {
                "CI_LAB_URL": "https://scheduler-probe:8800",
                "AGENTIHOOKS_LAB_REMOTE": "https://remote-probe:8790/repo.git",
            },
        ),
        patch.object(lint_landing, "promoted", return_value=base),
        patch.object(lint_landing, "changed", return_value=["scripts/rule.py"]),
        patch.object(publish, "git", side_effect=["promotion", head, "https://github.com/example/repo.git"] * 3),
        patch.object(lint_landing, "request") as request,
    ):
        with patch("urllib.request.urlopen", side_effect=ConnectionRefusedError("offline probe")) as read:
            unknown = lint_landing.check(Path.cwd(), "probe")
        if not unknown or "grade unknown" not in unknown or url not in unknown or request.called:
            return False
        if read.call_args.args[0] != url:
            return False
        with patch.object(publish, "read_grade", return_value={"grades": [grade]}):
            try:
                lint_landing.check(Path.cwd(), "probe")
            except SwarmError as exc:
                if "protected lab lint refuses" not in str(exc):
                    return False
            else:
                return False
            grade["checks"]["lint"]["status"] = "in_progress"
            try:
                lint_landing.check(Path.cwd(), "probe")
            except SwarmError as exc:
                return "compatibility is pending" in str(exc) and request.call_count == 1
    return False
