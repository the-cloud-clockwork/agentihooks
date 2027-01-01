"""Live check that a park judges a dependency by the commit it landed by, and frees a landed task whose worktree is gone,
asked of the installed code over answers of git and GitHub made up for it, with no repository, ledger or network read
or touched."""

from pathlib import Path
from subprocess import CompletedProcess
from typing import Any, cast
from unittest.mock import patch

from scripts.swarm import merge_queue, naming, publish, stack
from scripts.swarm.store import AgentRecord, SwarmError

BRANCH = "probe"
SHA = "d" * 40
COMMIT = f"https://github.com/o/r/commit/{SHA}"


def _git(argv: list[str]) -> CompletedProcess[str]:
    said = {"ls-remote": f"sha\trefs/heads/{BRANCH}", "merge-base": argv[-1], "rev-list": "1"}
    return CompletedProcess(argv, 0, stdout=said.get(argv[1], ""), stderr="")


def _base(status: str) -> str:
    """The base a park records while GitHub compares the commit with dev as status, or gives no answer for '', and the
    words of the refusal when the park is refused."""

    def rest(path: str, run: object) -> dict[str, Any]:
        if not status:
            raise SwarmError("gh: timed out")
        return {"status": status} if "/compare/" in path else {"commit": {"message": "probe"}}

    with patch.object(stack, "shell", _git), patch.object(merge_queue, "rest", rest):
        try:
            return str(cast(Any, stack)._stacked_base([{"id": "probe", "branch": BRANCH, "pr_url": COMMIT}], []))
        except SwarmError as error:
            return str(error)


def _parkable(commits: int, dirty: bool = False) -> bool:
    def git(argv: list[str]) -> CompletedProcess[str]:
        said = {"ls-remote": "", "rev-parse": "head", "rev-list": str(commits), "status": " M work" if dirty else ""}
        return CompletedProcess(argv, 0, stdout=said.get(argv[1], ""), stderr="")

    with patch.object(stack, "shell", git):
        try:
            cast(Any, stack)._pushed(BRANCH)
        except SwarmError:
            return False
    return True


def _cleaned(message: str, worktree: bool = False) -> str:
    """The commit a park takes for a task that recorded no link and whose worktree is gone, while the one commit of dev
    git finds carries message, or '' when the park is refused."""

    def git(argv: list[str]) -> CompletedProcess[str]:
        return CompletedProcess(argv, 0, stdout=f"{SHA} 0 {message}" if "log" in argv else "", stderr="")

    here, agent = Path("/probe"), AgentRecord(naming.build("engineer", "a1b2c3", 1), "eng", BRANCH)
    left: list[tuple[Path, dict[str, Any], Path]] = [(here, {}, here)] if worktree else []
    with (
        patch.object(stack, "shell", git),
        patch.object(publish, "current_worktree", return_value=None),
        patch.object(publish, "task_repositories", return_value=[here]),
        patch.object(publish, "task_worktrees", return_value=iter(left)),
    ):
        try:
            found = cast(Any, stack)._landed({"id": BRANCH}, agent, "")
        except SwarmError:
            return ""
    return str(found[1])


def judged() -> bool:
    return (
        _base("ahead") == "origin/dev"
        and _base("diverged") == f"origin/{BRANCH}"
        and COMMIT in _base("")
        and _parkable(0)
        and not _parkable(1)
        and not _parkable(0, dirty=True)
        and _cleaned(f"fix: task {BRANCH}") == SHA
        and not _cleaned(f"fix: task {BRANCH}-other")
        and not _cleaned(f"fix: task {BRANCH}", worktree=True)
    )
