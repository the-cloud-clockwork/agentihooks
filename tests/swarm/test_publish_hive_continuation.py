from types import SimpleNamespace

import pytest

from scripts.swarm import publish
from tests.swarm.test_publish import git, publication, repository  # noqa: F401


@pytest.mark.feature("successor-keeps-predecessor-branch")
def test_direct_hive_successor_keeps_the_predecessor_delivery(
    publication: SimpleNamespace,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    p = publication
    predecessor_head = git(p.root, "rev-parse", "HEAD")
    git(p.root, "push", "origin", "HEAD:predecessor")
    url = "https://github.com/example/repo/pull/7"
    remote = str(p.repo.parent / "remote.git")
    p.task.update(
        branch="predecessor",
        branch_repo=remote,
        pr_url=url,
        repository_branches={f"/home/worker/dev/{p.repo.name}": "predecessor", "/hive/bundle": "kept"},
    )

    def open_head(origin: str, pull: str) -> str:
        assert origin == remote
        assert pull == url
        return "predecessor"

    monkeypatch.setattr(publish.publish_queue, "open_head", open_head)
    monkeypatch.chdir(p.root)
    result = publish.publish("swarm", p.agent, str(p.repo), p.ledger, "Continue predecessor", ["chosen.txt"])

    assert result["branch"] == p.task["branch"] == "predecessor"
    assert p.task["branch_repo"] == remote
    assert p.task["repository_branches"] == {str(p.repo): "predecessor", "/hive/bundle": "kept"}
    assert p.task["pr_url"] == url
    assert result["head"] != predecessor_head
    assert git(p.repo, "ls-remote", "origin", "refs/heads/predecessor").split()[0] == result["head"]
    assert git(p.repo, "ls-remote", "origin", "refs/heads/engineer-test") == ""


@pytest.mark.feature("successor-keeps-predecessor-branch")
def test_hive_checkout_keeps_its_exact_repository_key_and_the_predecessor_delivery(
    publication: SimpleNamespace,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    p = publication
    git(p.root, "push", "origin", "HEAD:predecessor")
    url = "https://github.com/example/repo/pull/7"
    remote = str(p.repo.parent / "remote.git")
    branches = {str(p.repo): "predecessor", "/hive/bundle": "kept"}
    p.task.update(branch="predecessor", branch_repo=remote, pr_url=url, repository_branches=dict(branches))

    def open_head(origin: str, pull: str) -> str:
        assert (origin, pull) == (remote, url)
        return "predecessor"

    monkeypatch.setattr(publish.publish_queue, "open_head", open_head)
    monkeypatch.chdir(p.root)
    result = publish.publish("swarm", p.agent, str(p.repo), p.ledger, "Continue predecessor", ["chosen.txt"])

    assert result["branch"] == p.task["branch"] == "predecessor"
    assert p.task["repository_branches"] == branches
    assert git(p.repo, "ls-remote", "origin", "refs/heads/predecessor").split()[0] == result["head"]
    assert git(p.repo, "ls-remote", "origin", "refs/heads/engineer-test") == ""
