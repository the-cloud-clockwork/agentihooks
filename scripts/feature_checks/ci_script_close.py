"""Live check that a landing of scripts only GitHub workflows start closes on its commit and a green job that ran them,
and that a script something else names, or nothing starts, is refused by its name alone, asked of the installed rule with
GitHub answered from memory."""

from collections.abc import Callable
from typing import Any
from unittest.mock import patch

from scripts.feature_checks import tests_only_close

TASK, LANDED, LATER = "probe", "a" * 40, "c" * 40
STARTED, BESIDE, LOOSE, SHARED = "ci/prove.sh", "ci/many.sh", "ci/loose.sh", "ci/shared.py"
STEP = "Prove the image"
WORKFLOW = f"""
on: {{push: {{branches: [dev]}}}}
jobs:
  image:
    steps:
      - run: python "$RUNNER_TEMP/grader/scripts/absent.py"
      - name: {STEP}
        run: bash ci/prove.sh && python ci/shared.py
"""
SOURCES = {
    ".github/workflows/image.yml": WORKFLOW,
    STARTED: 'bash "$(dirname "$0")/many.sh" "$1"\n',
    BESIDE: 'echo "$1"\n',
    LOOSE: 'echo "$1"\n',
    SHARED: "value = 1\n",
    "hooks/guard.py": "import importlib\n\nfrom ci import shared\n\n\ndef load(name):\n    return importlib.import_module(name)\n",
}


def closes() -> bool:
    """Whether both CI scripts close on a green step in a run red elsewhere, wait on a skipped one, and the loose and
    the shared script are each refused by name while the CI scripts beside them are not."""
    from scripts.swarm import fresh_proof

    waits = refusal(STARTED, step="skipped")
    held = {path: refusal(STARTED, BESIDE, path) for path in (LOOSE, SHARED)}
    return (
        refusal(STARTED, BESIDE) == ""
        and STARTED in waits
        and fresh_proof.NAMELESS not in waits
        and all(fresh_proof.NAMELESS in text and path in text and STARTED not in text for path, text in held.items())
    )


def refusal(*changed: str, step: str = "success") -> str:
    """Why the close of a task nobody marked, whose commit changed these files, is refused; empty when it closes."""
    from scripts.swarm import fresh_proof, github_reads, merge_queue

    def read(path: str) -> Any:
        return github(path, changed, step)

    def fetched(endpoint: str, fetch: Callable[[], str]) -> str:
        return fetch()

    def download(reader: Any, path: str, *, deadline: Any) -> bytes:
        return tests_only_close.archive(SOURCES)

    with (
        patch.object(fresh_proof, "_read", read),
        patch.object(github_reads, "job_log", fetched),
        patch.object(merge_queue.GitHubSourceControl, "download", download),
    ):
        url = f"https://github.com/{fresh_proof.PACKAGE}/commit/{LANDED}"
        return fresh_proof.unmarked({"id": TASK, "change": "diagnostic", "pr_url": url})


def github(path: str, changed: tuple[str, ...], step: str) -> Any:
    """The made up answer of GitHub to one read; a read this check does not know fails it."""
    run = {
        "id": 7,
        "head_sha": LATER,
        "head_branch": "dev",
        "event": "push",
        "status": "completed",
        "conclusion": "failure",
    }
    jobs: list[dict[str, Any]] = [
        {"name": "image", "conclusion": "success", "steps": [{"name": STEP, "conclusion": step}]},
        {"name": "lint", "conclusion": "failure", "steps": []},
    ]
    answers: dict[str, Any] = {
        f"commits/{LANDED}?": {"files": [{"filename": name} for name in changed]},
        "commits?": [{"sha": LANDED, "commit": {"message": f"Repair, task {TASK}"}}],
        "git/trees/": {"truncated": False, "tree": [{"path": name, "type": "blob"} for name in SOURCES]},
        "actions/workflows/image.yml/runs?": {"workflow_runs": [run]},
        f"compare/{LANDED}...{LATER}": {"status": "ahead"},
        "actions/runs/7/jobs?": {"jobs": jobs},
    }
    asked = path.split("/", 3)[3]
    return next(answer for start, answer in answers.items() if asked.startswith(start))
