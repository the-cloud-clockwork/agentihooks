from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts.swarm import publish, stack
from tests.swarm.test_publish import git, publication, repository  # noqa: F401


@pytest.mark.feature("swarm-restack-keeps-pull-request-branch")
def test_parked_successor_with_an_open_pull_request_grades_and_pushes_its_branch(
    publication: SimpleNamespace,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    p = publication
    root, repo = p.root, p.repo
    (root / "chosen.txt").write_text("before")
    git(repo, "switch", "-c", "blocker")
    (repo / "blocker.txt").write_text("dependency")
    git(repo, "add", "blocker.txt")
    git(repo, "commit", "-qm", "Dependency work")
    base = git(repo, "rev-parse", "HEAD")
    git(root, "merge", "--no-edit", "blocker")
    (root / "task.txt").write_text("parked work")
    git(root, "add", "task.txt")
    git(root, "commit", "-qm", "Parked task work")
    parked = git(root, "rev-parse", "HEAD")
    git(root, "push", "origin", "HEAD:predecessor")
    git(repo, "switch", "dev")
    git(repo, "merge", "--squash", "blocker")
    git(repo, "commit", "-qm", "Squash dependency")
    git(repo, "push", "origin", "dev")
    url = "https://github.com/example/repo/pull/7"
    p.task.update(branch="predecessor", pr_url=url, parked_on=["dependency"], stacked_base=base)
    p.ledger.state = lambda slug: {"tasks": [p.task, {"id": "dependency", "state": "done"}]}
    monkeypatch.setattr(publish.publish_queue, "open_head", lambda remote, pull: "predecessor" if pull == url else "")
    graded: list[str] = []
    native = publish.native_gate

    def gate(python: str, checkout: Path, branch: str) -> list[str]:
        graded.append(branch)
        return native(python, checkout, branch)

    monkeypatch.setattr(publish, "native_gate", gate)
    publish.prepare("swarm", p.agent, str(repo), p.ledger)
    assert p.task["branch"] == "predecessor"
    monkeypatch.chdir(root)

    stack.restack("swarm", p.agent, p.ledger)

    assert p.task["branch"] == "predecessor"
    assert p.task["repository_branches"] == {str(repo): "predecessor"}
    (root / "chosen.txt").write_text("after")
    result = publish.publish("swarm", p.agent, str(repo), p.ledger, "Continue task", ["chosen.txt"])

    head = git(root, "rev-parse", "HEAD")
    assert result["branch"] == p.task["branch"] == "predecessor"
    assert graded == ["predecessor"]
    assert git(root, "ls-remote", "origin", "refs/heads/predecessor").split()[0] == head
    assert git(root, "ls-remote", "origin", "refs/heads/engineer-test") == ""
    assert git(root, "merge-base", parked, head) == parked
    assert (root / "task.txt").read_text() == "parked work"
