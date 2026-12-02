from collections.abc import Callable
from typing import Any

import pytest

from scripts.swarm import cli
from scripts.swarm.store import AgentRecord
from scripts.swarm_ledger import ledger
from tests.helpers.seat import seat as seat
from tests.swarm.memory_fixture import tmp_path as tmp_path
from tests.swarm.test_cli import env as env
from tests.swarm.test_cli import run, started

SLUG = "task-repositories"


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


@pytest.mark.feature("task-branch-repository-aliases")
@pytest.mark.parametrize("branch", ["recorded", ""])
def test_task_branch_updates_every_repository_alias(monkeypatch: pytest.MonkeyPatch, branch: str) -> None:
    from types import SimpleNamespace

    sent = []
    task = {
        "branch": "predecessor",
        "repository_branches": {
            "/old/agentihooks": "stale",
            "/prior/AGENTIHOOKS": "predecessor",
            "/current/agentihooks": "predecessor",
            "/workspace/bundle": "predecessor",
        },
    }
    store = SimpleNamespace(config=lambda slug: SimpleNamespace(repo="/current/agentihooks"))
    monkeypatch.setattr(ledger.ports, "swarm", lambda: SimpleNamespace(store=SimpleNamespace(connect=lambda: store)))
    monkeypatch.setattr(ledger, "resource", lambda slug, path: task)
    monkeypatch.setattr(ledger, "send", lambda args, kind, **fields: sent.append(fields))
    args = ledger.build_parser().parse_args(["--slug", SLUG, "--as", "swarm", "task", "set", "t1", f"branch={branch}"])
    ledger.cmd_task(args)
    expected = {"/workspace/bundle": "predecessor"}
    if branch:
        expected.update(
            {"/old/agentihooks": "recorded", "/prior/AGENTIHOOKS": "recorded", "/current/agentihooks": "recorded"}
        )
    assert sent == [{"item": "tasks/t1", "fields": {"branch": branch, "repository_branches": expected}}]
