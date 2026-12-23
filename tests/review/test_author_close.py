import json
from typing import Any

import pytest

from scripts.gates import log as gate_log
from scripts.review import cli as review_cli
from scripts.review import record
from scripts.swarm import cli
from tests.helpers.seat import SLUG, seat_agent
from tests.review.fakes import FakeForge
from tests.swarm.test_cli import env as swarm_env
from tests.swarm.test_cli import run

env = swarm_env

pytestmark = pytest.mark.feature("author-read-landed-findings")
COMMIT = f"https://github.com/o/r/commit/{'a' * 40}"
OTHER = f"https://github.com/o/r/commit/{'b' * 40}"


class CommitForge(FakeForge):
    def commit(self, head: str) -> str:
        return f"https://github.com/o/r/commit/{head}"

    def post_commit(self, head: str, body: str) -> str:
        self.posts.append((0, body))
        return f"https://github.com/o/r/commit/{head}#commitcomment-{len(self.posts)}"


def author(env: Any, monkeypatch: pytest.MonkeyPatch) -> tuple[Any, Any, Any]:
    store, ledger, _ = env
    run("sw", "create", "--repo", "/repo")
    agent = seat_agent(store, ledger, SLUG, "t1")
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", agent.name)
    monkeypatch.setattr(cli.ledger_events, "landed", lambda url: "Land t1")
    monkeypatch.setattr(cli.ledger_events, "view", None)
    return store, ledger, agent


def finding(store: Any, url: str = COMMIT, readers: tuple[str, ...] = (), by: str = "reader") -> None:
    head = record.commit_of(url)
    item = record.Finding("f1", "Read this finding", "https://comment/1", by, "r1", read_by=readers)
    record._write(store, SLUG, url, head, lambda found: found._replace(findings=(item,)), "r1")


@pytest.mark.feature("author-read-landed-findings")
def test_author_close_records_the_unread_commit_before_releasing_its_claim(
    env: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, ledger, agent = author(env, monkeypatch)
    monkeypatch.delenv("AGENTIHOOKS_REVIEW_AUTHOR_MODE", raising=False)
    finding(store)
    assert run("sw", "done", "--commit", COMMIT) == 0
    rows = [row for row in gate_log.recent(SLUG) if row["gate"] == "author-read"]
    assert len(rows) == 1
    assert (rows[0]["kind"], rows[0]["agent"], rows[0]["task"]) == ("observe", agent.name, "t1")
    assert COMMIT in rows[0]["reason"] and "f1" in rows[0]["reason"]
    assert ledger.rows["t1"]["state"] == "done"


@pytest.mark.feature("author-read-landed-findings")
def test_author_close_requires_its_own_read_on_the_exact_landed_commit_when_enforced(
    env: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    store, ledger, agent = author(env, monkeypatch)
    monkeypatch.setenv("AGENTIHOOKS_REVIEW_AUTHOR_MODE", "enforce")
    finding(store, OTHER, (agent.name,))
    finding(store, readers=("another-author",))
    assert run("sw", "done", "--commit", COMMIT) == 1
    assert COMMIT in capsys.readouterr().err
    assert ledger.rows["t1"]["state"] == "claimed"
    assert store.claimant(SLUG, "t1") == agent.name
    assert run("sw", "exit") == 1
    monkeypatch.setattr(review_cli, "connect", lambda: store)
    monkeypatch.setattr(review_cli, "_forge", CommitForge)
    assert review_cli.main(["read", COMMIT, "--slug", SLUG]) == 0
    assert record.read(store, SLUG, COMMIT, "a" * 40).findings[0].read_by == ("another-author", agent.name)
    assert run("sw", "done", "--commit", COMMIT) == 0
    assert ledger.rows["t1"]["state"] == "done"


@pytest.mark.parametrize("own", [False, True])
@pytest.mark.feature("author-read-landed-findings")
def test_author_close_allows_no_independent_finding_on_its_commit(
    env: Any, monkeypatch: pytest.MonkeyPatch, own: bool
) -> None:
    store, ledger, agent = author(env, monkeypatch)
    monkeypatch.setenv("AGENTIHOOKS_REVIEW_AUTHOR_MODE", "enforce")
    finding(store, OTHER)
    if own:
        finding(store, by=agent.name)
    assert run("sw", "done", "--commit", COMMIT) == 0
    assert ledger.rows["t1"]["state"] == "done"
    assert not [row for row in gate_log.recent(SLUG) if row["gate"] == "author-read"]


@pytest.mark.feature("author-read-landed-findings")
def test_the_review_commands_post_and_read_a_real_commit_without_a_merge_group(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from tests.review.fakes import REVIEWER, swarm

    store = swarm()
    forge = CommitForge()
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", REVIEWER)
    monkeypatch.setattr(review_cli, "connect", lambda: store)
    monkeypatch.setattr(review_cli, "_forge", lambda: forge)
    assert review_cli.main(["post", COMMIT, "--slug", SLUG, "--finding", "Genuine finding"]) == 0
    posted = json.loads(capsys.readouterr().out)
    assert posted["url"] == COMMIT and posted["head"] == "a" * 40
    assert posted["findings"][0]["comment"].endswith("#commitcomment-1")
    assert record.done_refusal(store, SLUG, "review", "review", "r1") is None
    store.agents(SLUG)[0].name = "author"
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", "author")
    assert review_cli.main(["read", COMMIT, "--slug", SLUG, "--answer", "Acknowledged"]) == 0
    marked = json.loads(capsys.readouterr().out)
    assert marked["findings"][0]["read_by"] == ["author"]
    assert marked["findings"][0]["answer"] == "Acknowledged"
