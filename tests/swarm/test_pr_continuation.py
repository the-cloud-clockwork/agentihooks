import json
from typing import Any

import pytest

from scripts.swarm import cli
from scripts.swarm.store import RedisStore
from tests.helpers.seat import seat  # noqa: F401
from tests.swarm.test_cli import env, run  # noqa: F401
from tests.swarm.test_pull_scope_pr import started  # noqa: F401


@pytest.mark.feature("successor-keeps-predecessor-branch")
@pytest.mark.parametrize("repository_key", ["/repo", "/home/worker/dev/repo"])
def test_successor_registers_the_predecessor_pull_request_without_changing_delivery(
    started: tuple[RedisStore, Any, list[tuple[str, Any, Any]]],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    repository_key: str,
) -> None:
    _, ledger, _ = started
    url = "https://github.com/example/repo/pull/7"
    branch = "engineer-predecessor-0001"
    repo = "https://github.com/example/repo"
    branches = {repository_key: branch, "/bundle": "engineer-predecessor-bundle"}
    ledger.rows["t1"].update(
        branch=branch,
        branch_repo=repo,
        repository_branches=dict(branches),
        pr_url=url,
    )
    monkeypatch.setattr(cli, "pull_branch", lambda _: (branch, repo, 7, "a" * 40))
    capsys.readouterr()

    assert run("sw", "pr", url) == 0

    row = ledger.rows["t1"]
    assert row["branch"] == branch
    assert row["branch_repo"] == repo
    assert row["repository_branches"] == branches
    assert row["pr_url"] == url
    out = json.loads(capsys.readouterr().out)
    assert out["branch"] == branch
    assert out["branch_repo"] == repo
    assert out["pr_url"] == url
