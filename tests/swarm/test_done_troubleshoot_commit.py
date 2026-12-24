"""A troubleshoot task that landed by a commit closes through swarm done, and its fresh check gets that commit."""

import json
from typing import Any

import pytest

from scripts.swarm import cli, fresh_proof
from scripts.swarm.ledger_events import PullRequest
from scripts.swarm.store import SwarmError
from tests.helpers.seat import SLUG, seat_agent
from tests.swarm.test_cli import env, run

_fixture = env
COMMIT = f"https://github.com/o/r/commit/{'a' * 40}"
PULL = "https://github.com/o/r/pull/9"
CAUSE = ("--root-cause", "a stale lock", "--evidence", "the log names it")
PROOF = (*CAUSE, "--fix", "release the lock")
KEPT = {"root_cause": "a stale lock", "evidence": "the log names it", "fix": "release the lock"}
CHECK = "fresh-receipt-rule"


@pytest.fixture
def seated(env: Any, monkeypatch: pytest.MonkeyPatch) -> Any:  # noqa: F811
    store, rows, _ = env
    run("sw", "create", "--repo", "/repo")
    seat_agent(store, rows, SLUG, "t1")
    seat_agent(store, rows, SLUG, "t2")
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", "engineer@a1b2c3-0001")
    rows.rows["t1"]["kind"] = "troubleshoot"
    rows.on_dev = {COMMIT: "Release the lock; task t1"}

    def landed(url: str) -> str:
        return rows.on_dev.get(url, "")

    def view(url: str) -> PullRequest | None:
        return rows.pulls.get(url)

    monkeypatch.setattr(cli.ledger_events, "landed", landed)
    monkeypatch.setattr(cli.ledger_events, "view", view)
    return env


@pytest.fixture
def judged(seated: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    """The seated task marked as a fix, behind the ledger write that refuses a fix without its receipt."""
    store, rows, _ = seated
    rows.rows["t1"][fresh_proof.FIELD] = CHECK
    written = rows.update_task

    def update_task(slug: str, task_id: str, fields: dict[str, Any], **guards: Any) -> Any:
        if refusal := fresh_proof.require(store.redis, slug, {**rows.rows[task_id], **fields}):
            raise SwarmError(refusal)
        return written(slug, task_id, fields, **guards)

    monkeypatch.setattr(rows, "update_task", update_task)
    return seated


@pytest.mark.feature("troubleshoot-landing-closes-its-task")
def test_a_troubleshoot_task_closes_on_its_commit_and_keeps_its_proof(seated: Any) -> None:
    row = seated[1].rows["t1"]
    assert run("sw", "done", "--commit", COMMIT, *PROOF) == 0
    assert (row["state"], row["pr_url"], row["proof"]) == ("done", COMMIT, KEPT)


@pytest.mark.feature("troubleshoot-landing-closes-its-task")
@pytest.mark.parametrize("flags", [("--commit", COMMIT, *PROOF), (*CAUSE, "--fix", COMMIT)], ids=["commit", "fix"])
def test_the_fresh_check_of_a_troubleshoot_fix_waits_under_its_commit(
    judged: Any, capsys: pytest.CaptureFixture[str], flags: tuple[str, ...]
) -> None:
    store, rows, _ = judged
    capsys.readouterr()
    assert run("sw", "done", *flags) == 1
    assert "waits for a session started after its release" in capsys.readouterr().err
    assert json.loads(store.redis.hget(fresh_proof.PENDING, f"{SLUG}/t1"))["pr_url"] == COMMIT
    receipt = {"passed": True, "check": CHECK, "pr_url": COMMIT, "started_ms": 2, "published_ms": 1}
    store.redis.hset(fresh_proof.RECEIPTS, f"{SLUG}/t1", json.dumps(receipt))
    assert run("sw", "done", *flags) == 0
    assert (rows.rows["t1"]["state"], rows.rows["t1"]["pr_url"]) == ("done", COMMIT)


@pytest.mark.feature("troubleshoot-landing-closes-its-task")
def test_a_troubleshoot_task_stays_open_while_dev_lacks_its_commit(
    seated: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    rows = seated[1]
    rows.on_dev = {}
    capsys.readouterr()
    assert run("sw", "done", "--commit", COMMIT, *PROOF) == 1
    assert f"commit {COMMIT} is not on dev" in capsys.readouterr().err
    assert rows.rows["t1"]["state"] == "claimed"


@pytest.mark.feature("troubleshoot-landing-closes-its-task")
@pytest.mark.parametrize(("flags", "missing"), [((), "--root-cause, --evidence"), (CAUSE, "--fix or --filed")])
def test_a_troubleshoot_task_with_a_commit_still_needs_its_proof(
    seated: Any, capsys: pytest.CaptureFixture[str], flags: tuple[str, ...], missing: str
) -> None:
    capsys.readouterr()
    assert run("sw", "done", "--commit", COMMIT, *flags) == 1
    assert missing in capsys.readouterr().err


@pytest.mark.feature("troubleshoot-landing-closes-its-task")
def test_a_commit_never_closes_a_troubleshoot_task_past_its_open_pull_request(
    seated: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    rows = seated[1]
    rows.rows["t1"]["pr_url"] = PULL
    rows.pulls[PULL] = PullRequest("OPEN", None, 1, False)
    capsys.readouterr()
    assert run("sw", "done", "--commit", COMMIT, *PROOF) == 1
    assert f"pull request {PULL} is open, not merged" in capsys.readouterr().err
    rows.pulls[PULL] = PullRequest("MERGED", 1, 1, False)
    assert run("sw", "done", *PROOF) == 0
    assert (rows.rows["t1"]["state"], rows.rows["t1"]["pr_url"]) == ("done", PULL)


@pytest.mark.feature("troubleshoot-landing-closes-its-task")
def test_an_unmarked_troubleshoot_task_names_any_commit_as_its_fix(seated: Any) -> None:
    rows = seated[1]
    rows.on_dev = {}
    assert run("sw", "done", *CAUSE, "--fix", COMMIT) == 0
    assert rows.rows["t1"]["state"] == "done"
