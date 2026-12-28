from types import SimpleNamespace

import pytest

from scripts.swarm import publish
from tests.swarm import test_publish

pytestmark = pytest.mark.unit
publication = test_publish.publication
repository = test_publish.repository
git = test_publish.git


@pytest.mark.feature("swarm-publish-landed-task")
def test_publish_after_a_direct_landing_keeps_the_successor_branch(
    publication: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    p = publication
    git(p.root, "push", "origin", "HEAD:predecessor")
    url = f"https://github.com/example/repo/commit/{git(p.root, 'rev-parse', 'HEAD')}"
    p.task.update(branch="predecessor", pr_url=url)
    monkeypatch.setattr(publish.publish_queue, "open_head", lambda remote, pull: "")
    monkeypatch.chdir(p.root)

    result = publish.publish("swarm", p.agent, str(p.repo), p.ledger, "Publish after landing", ["chosen.txt"])

    assert result["branch"] == p.task["branch"] == "engineer-test"
    assert p.task["pr_url"] == url
    assert git(p.repo, "ls-remote", "origin", "refs/heads/engineer-test").split()[0] == result["head"]
