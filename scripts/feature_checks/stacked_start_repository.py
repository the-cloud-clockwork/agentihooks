"""Live check that the installed code lets a task stack on an open dependency only in a repository both work in, asked
over made up rows: nothing reads the store, GitHub or a checkout."""

from typing import Any

HOME, OTHER = "example.invalid/probe/home", "example.invalid/probe/other"


def _row(*repositories: str) -> dict[str, Any]:
    branches = dict.fromkeys(repositories, "probe-branch")
    return {"branch": "probe-branch", "branch_repo": repositories[0], "repository_branches": branches}


def same_repository_only() -> bool:
    from scripts.swarm.dependency_branches import shared_branch

    home, other, both = _row(HOME), _row(OTHER), _row(OTHER, HOME)
    shared = [shared_branch(home, task, HOME) for task in (home, {}, both)]
    apart = [shared_branch(home, other, HOME), shared_branch(other, home, HOME)]
    return shared == [(HOME, "probe-branch")] * 3 and apart == [None, None]
