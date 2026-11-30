import json
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.swarm import cli, publish
from scripts.swarm.store import RedisStore
from scripts.tick.ports.source_control import ChangeRef, ChangeState
from tests.helpers.seat import seat  # noqa: F401
from tests.swarm.test_cli import env, run  # noqa: F401
from tests.swarm.test_publish import git, publication, repository  # noqa: F401
from tests.swarm.test_pull_scope_pr import started  # noqa: F401


@pytest.mark.feature("successor-keeps-predecessor-branch")
def test_successor_registers_the_predecessor_pull_request_without_changing_delivery(
    started: tuple[RedisStore, Any, list[tuple[str, Any, Any]]],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _, ledger, _ = started
    url = "https://github.com/example/repo/pull/7"
    branch = "engineer-predecessor-0001"
    repo = "https://github.com/example/repo"
    branches = {"/home/worker/dev/repo": branch, "/bundle": "engineer-predecessor-bundle"}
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


@pytest.mark.feature("successor-keeps-predecessor-branch")
@pytest.mark.parametrize("known_head", ["predecessor", ""], ids=["open-head", "missing-head"])
def test_successor_prepares_publishes_and_registers_the_predecessor_pull_request(
    publication: SimpleNamespace,  # noqa: F811
    started: tuple[RedisStore, Any, list[tuple[str, Any, Any]]],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    known_head: str,
) -> None:
    p = publication
    git(p.root, "push", "origin", "HEAD:predecessor")
    url = "https://github.com/example/repo/pull/7"
    remote = str(p.repo.parent / "remote.git")
    delivery = {str(p.repo): "predecessor", "/hive/bundle": "kept"}
    p.task.update(branch="predecessor", branch_repo=remote, pr_url=url, repository_branches=dict(delivery))
    _, ledger, _ = started
    p.task.update({key: value for key, value in ledger.rows["t1"].items() if key not in p.task})
    ledger.rows["t1"] = p.task

    def open_head(origin: str, pull: str) -> str:
        assert (origin, pull) == (remote, url)
        return known_head

    def change(asked: str, refused: str) -> ChangeState:
        assert (asked, refused) == (url, f"cannot read pull request {url}")
        reference = ChangeRef("example/repo", 7)
        return ChangeState(
            reference, "open", "a" * 40, "dev", False, url, "predecessor", head_repository="example/repo"
        )

    monkeypatch.setattr(publish.publish_queue, "open_head", open_head)
    monkeypatch.setattr(publish.stack, "change", change)
    publish.prepare("swarm", p.agent, str(p.repo), p.ledger)

    assert (p.task["branch"], p.task["repository_branches"]) == ("predecessor", delivery)

    monkeypatch.chdir(p.root)
    result = publish.publish("swarm", p.agent, str(p.repo), p.ledger, "Continue predecessor", ["chosen.txt"])

    assert result["branch"] == p.task["branch"] == "predecessor"
    assert p.task["repository_branches"] == delivery
    assert git(p.repo, "ls-remote", "origin", "refs/heads/predecessor").split()[0] == result["head"]
    assert git(p.repo, "ls-remote", "origin", "refs/heads/engineer-test") == ""

    monkeypatch.setattr(cli, "pull_branch", lambda _: ("predecessor", remote, 7, result["head"]))

    assert run("sw", "pr", url) == 0

    row = ledger.rows["t1"]
    assert (row["branch"], row["branch_repo"], row["pr_url"]) == ("predecessor", remote, url)
    assert row["repository_branches"] == delivery
