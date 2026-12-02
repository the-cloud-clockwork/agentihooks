from collections.abc import Callable
from typing import Any

import pytest

from scripts.swarm import cli
from scripts.swarm.store import AgentRecord
from tests.helpers.seat import seat as seat
from tests.swarm.memory_fixture import tmp_path as tmp_path
from tests.swarm.test_cli import env as env
from tests.swarm.test_cli import run, started


@pytest.mark.feature("task-branch-repository-aliases")
@pytest.mark.parametrize("origin", ["https://github.com/o/agentihooks.git", "git@github.com:o/agentihooks.git", ""])
def test_swarm_branch_updates_every_repository_alias(
    env: tuple[Any, Any, Any],
    seat: Callable[..., AgentRecord],
    monkeypatch: pytest.MonkeyPatch,
    origin: str,
) -> None:
    _, ledger, _ = env
    run("sw", "create", "--repo", "/current/agentihooks")
    started(env, seat)
    ledger.rows["t1"].update(
        {
            "branch": "predecessor",
            "repository_branches": {
                "/old/agentihooks": "stale",
                "/prior/AGENTIHOOKS": "predecessor",
                "/current/agentihooks": "predecessor",
                "/workspace/bundle": "predecessor",
            },
        }
    )
    monkeypatch.setattr(cli, "worktree_branch", lambda recorded: "engineer-a1b2c3-0001")
    monkeypatch.setattr(cli, "origin_repo", lambda: origin)

    assert run("sw", "--as", "engineer@a1b2c3-0001", "branch") == 0

    assert ledger.rows["t1"]["branch"] == "engineer-a1b2c3-0001"
    assert ledger.rows["t1"]["branch_repo"] == origin
    assert ledger.rows["t1"]["repository_branches"] == {
        "/old/agentihooks": "engineer-a1b2c3-0001",
        "/prior/AGENTIHOOKS": "engineer-a1b2c3-0001",
        "/current/agentihooks": "engineer-a1b2c3-0001",
        "/workspace/bundle": "predecessor",
    }
