"""Live check that a park judges a dependency by the commit it landed by, asked of the installed code over answers of git
and GitHub made up for it, with no repository, ledger or network read or touched."""

from subprocess import CompletedProcess
from typing import Any, cast
from unittest.mock import patch

from scripts.swarm import merge_queue, stack
from scripts.swarm.store import SwarmError

BRANCH = "probe"
COMMIT = f"https://github.com/o/r/commit/{'d' * 40}"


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


def judged() -> bool:
    """Whether a commit on dev gives the dev base, one dev lacks the branch's own, and no answer refuses the park."""
    return _base("ahead") == "origin/dev" and _base("diverged") == f"origin/{BRANCH}" and COMMIT in _base("")
