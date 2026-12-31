"""Live check that a landing asks GitHub for the combined landing proof, so a green type job beside failed tests lets
no landing pass, over a throwaway repository and a stand in for GitHub."""

import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, cast
from unittest.mock import patch

READ_S = 10


def _repository(root: Path) -> str:
    """Make a branch that changes Python beside a known dev and return its tree."""
    from scripts.swarm import fresh_checks

    options = cast(Any, fresh_checks)._probe_git()

    def git(*words: str) -> str:
        command = ["git", *options, "-C", str(root), *words]
        return subprocess.run(command, check=True, capture_output=True, text=True, timeout=30).stdout.strip()

    git("init", "-q", "-b", "base")
    git("commit", "-q", "--allow-empty", "-m", "base")
    git("remote", "add", "origin", "https://github.com/probe/probe.git")
    git("update-ref", "refs/remotes/origin/dev", "HEAD")
    git("switch", "-q", "-c", "new")
    (root / "probe.py").write_text("P = 1\n")
    git("add", ".")
    git("commit", "-q", "-m", "probe")
    return git("rev-parse", "HEAD^{tree}")


def _states(root: Path, tree: str, conclusion: str) -> list[str]:
    """What the landing and its prepush notice read while the type job is green and the combined proof ended so."""
    from scripts import ci_prepush
    from scripts.ci_prepush import type_proof
    from scripts.swarm import landing, merge_queue, run_wait

    def jobs(ended: str) -> dict[str, Any]:
        return {"nodes": [{"status": "COMPLETED", "conclusion": ended}]}

    suite = {
        "branch": None,
        "commit": {"tree": {"oid": tree}},
        "checkRuns": jobs("SUCCESS"),
        "landingChecks": jobs(conclusion),
    }
    answer = {"resource": {"runs": {"nodes": [{"url": "probe", "checkSuite": suite}]}}}
    with (
        patch.object(merge_queue, "graphql", return_value=answer),
        patch.object(run_wait, "static_findings", return_value=("", [])),
        patch.object(type_proof, "_keep"),
    ):
        asked = [
            cast(Any, landing)._asked(root),
            cast(Any, ci_prepush)._type_proof(root, ci_prepush.BASE, "", True),
        ]
        for question in asked:
            question.reader.join(READ_S)
    return [state for question in asked for state, _ in question.found]


def asks() -> bool:
    """Whether a landing and its prepush notice both read red on a failed combined proof beside a green type job, and
    both green once the combined proof is green."""
    with TemporaryDirectory() as folder:
        root = Path(folder)
        tree = _repository(root)
        return _states(root, tree, "FAILURE") == ["red"] * 2 and _states(root, tree, "SUCCESS") == ["green"] * 2
