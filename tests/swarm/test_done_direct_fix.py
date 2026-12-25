"""A marked fix that landed straight on dev waits for its fresh session check with no agent and closes on its receipt."""

import json
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from scripts.feature_checks import direct_fix_wait
from scripts.swarm import cli, fresh_proof, linked_issues, ready
from scripts.swarm.store import SwarmError
from tests.helpers.seat import SLUG, seat_agent
from tests.swarm.test_cli import env, run

_fixture = env
COMMIT = f"https://github.com/o/r/commit/{'a' * 40}"
CHECK = "fresh-receipt-rule"
AGENT = "engineer@a1b2c3-0001"
WAITING = ("open", "", fresh_proof.FRESH, COMMIT)


def judge(store: Any, rows: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """Put ``rows`` behind the ledger write that refuses to close a fix without its receipt, and only that write."""
    written = rows.update_task

    def update_task(slug: str, task_id: str, fields: dict[str, Any], **guards: Any) -> Any:
        after = {**rows.rows[task_id], **fields}
        if after["state"] == "done" and (refusal := fresh_proof.require(store.redis, slug, after)):
            raise SwarmError(refusal)
        return written(slug, task_id, fields, **guards)

    monkeypatch.setattr(rows, "update_task", update_task)


def turn(store: Any, rows: Any) -> list[str]:
    """One merge pass over every task, with no pull request to read."""

    def unread(url: str) -> None:
        pytest.fail(f"read {url} as a pull request")

    seen = {task_id: dict(row) for task_id, row in rows.rows.items()}
    return ready.merge_pass(ready.Pass(store, SLUG, rows, unread, unread, 1), seen)


def prove(store: Any, url: str = COMMIT) -> None:
    receipt = {"passed": True, "check": CHECK, "pr_url": url, "started_ms": 2, "published_ms": 1}
    store.redis.hset(fresh_proof.RECEIPTS, f"{SLUG}/t1", json.dumps(receipt))


def held(rows: Any) -> tuple[str, ...]:
    row = rows.rows["t1"]
    return tuple(row.get(key, "") for key in ("state", "claimed_by", "awaiting", "pr_url"))


def seat_state(store: Any) -> str:
    return next(agent.state for agent in store.agents(SLUG) if agent.name == AGENT)


@pytest.fixture
def landed(env: Any, monkeypatch: pytest.MonkeyPatch) -> Any:  # noqa: F811
    """An agent on a marked fix whose commit is on dev, behind the ledger's own refusal."""
    store, rows, _ = env
    run("sw", "create", "--repo", "/repo")
    seat_agent(store, rows, SLUG, "t1")
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", AGENT)
    rows.rows["t1"].update({"change": "fix", fresh_proof.FIELD: CHECK})
    rows.on_dev = {COMMIT: "Release the seat; task t1"}

    def message(url: str) -> str | None:
        return rows.on_dev.get(url, "")

    monkeypatch.setattr(cli.ledger_events, "landed", message)
    judge(store, rows, monkeypatch)
    return env


@pytest.mark.feature("direct-fix-waits-without-agent")
def test_a_direct_landing_ends_its_agent_at_once_and_closes_on_its_receipt(
    landed: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    store, rows, _ = landed
    rows.rows["t1"]["group_members"] = ["t3"]
    rows.rows["t3"] = {"id": "t3", "lane": "eng", "state": "claimed", "claimed_by": "", "merged_into": "t1"}
    capsys.readouterr()
    assert run("sw", "done", "--commit", COMMIT) == 0
    said = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert (said["state"], said["awaiting"], said["pr_url"]) == ("open", fresh_proof.FRESH, COMMIT)
    assert said["next"].startswith("stop now")
    assert held(rows) == WAITING
    assert rows.rows["t1"]["proof"] == {"evidence": COMMIT}
    assert rows.rows["t3"]["state"] == "claimed"
    assert seat_state(store) == "finished"
    assert store.claimant(SLUG, "t1") is None
    assert json.loads(store.redis.hget(fresh_proof.PENDING, f"{SLUG}/t1"))["pr_url"] == COMMIT

    assert turn(store, rows) == []
    prove(store, f"https://github.com/o/r/commit/{'b' * 40}")
    assert turn(store, rows) == []
    assert held(rows) == WAITING

    prove(store)
    assert turn(store, rows) == ["task t1 done, a fresh session showed its fix"]
    assert held(rows) == ("done", "", "", COMMIT)
    assert rows.rows["t3"]["state"] == "done"


@pytest.mark.feature("direct-fix-waits-without-agent")
def test_a_direct_landing_whose_receipt_already_passed_closes_at_once(landed: Any) -> None:
    store, rows, _ = landed
    prove(store)
    assert run("sw", "done", "--commit", COMMIT) == 0
    assert held(rows)[0] == "done"


@pytest.mark.feature("direct-fix-waits-without-agent")
@pytest.mark.parametrize(
    ("known", "refusal"),
    [(frozenset[str](), "closes only on a registered fresh session check"), (None, "try again in a minute")],
    ids=["unregistered", "unanswered"],
)
def test_a_check_nobody_registered_or_confirmed_keeps_the_agent(
    landed: Any,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    known: frozenset[str] | None,
    refusal: str,
) -> None:
    store, rows, _ = landed
    rows.rows["t1"][fresh_proof.FIELD] = "no-such-check"

    def served(kept_s: float = 0) -> frozenset[str] | None:
        return known

    monkeypatch.setattr(fresh_proof, "served", served)
    capsys.readouterr()
    assert run("sw", "done", "--commit", COMMIT) == 1
    assert refusal in capsys.readouterr().err
    assert held(rows) == ("claimed", AGENT, "", "")
    assert seat_state(store) == "working"


@pytest.mark.feature("direct-fix-waits-without-agent")
@pytest.mark.parametrize(
    ("message", "refusal"),
    [("", "is not on dev"), ("Release it; task t9", "names neither task t1"), (None, "could not read commit")],
)
def test_a_commit_off_dev_or_of_another_task_never_waits(
    landed: Any, capsys: pytest.CaptureFixture[str], message: str | None, refusal: str
) -> None:
    store, rows, _ = landed
    rows.on_dev = {COMMIT: message}
    capsys.readouterr()
    assert run("sw", "done", "--commit", COMMIT) == 1
    assert refusal in capsys.readouterr().err
    assert held(rows) == ("claimed", AGENT, "", "")
    assert seat_state(store) == "working"


@pytest.mark.feature("direct-fix-waits-without-agent")
def test_a_claim_lost_during_the_close_leaves_the_task_to_its_new_owner(
    landed: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _, rows, _ = landed
    judged = rows.update_task

    def update_task(slug: str, task_id: str, fields: dict[str, Any], **guards: Any) -> Any:
        if fields.get("state") == "done":
            rows.rows["t1"]["claimed_by"] = "engineer@a1b2c3-0009"
        return judged(slug, task_id, fields, **guards)

    monkeypatch.setattr(rows, "update_task", update_task)
    capsys.readouterr()
    assert run("sw", "done", "--commit", COMMIT) == 1
    assert "waits for a session started after its release" in capsys.readouterr().err
    assert held(rows) == ("claimed", "engineer@a1b2c3-0009", "", "")


@pytest.mark.feature("direct-fix-waits-without-agent")
def test_the_recorded_issue_of_a_direct_landing_closes_with_its_commit(monkeypatch: pytest.MonkeyPatch) -> None:
    provider = MagicMock()
    provider.issue_state.return_value = "open"

    def source_control(url: str) -> tuple[Any, str]:
        return provider, url

    def change(url: str, refused: str) -> None:
        pytest.fail(f"read {url} as a pull request")

    monkeypatch.setattr(linked_issues.stack, "source_control", source_control)
    monkeypatch.setattr(linked_issues.stack, "change", change)
    issue = "https://github.com/o/r/issues/5"
    rows = {"t1": {"id": "t1", "state": "done", "issue_url": issue}}
    assert linked_issues.settle(COMMIT, ["t1"], rows) == [f"closed issue {issue}"]
    assert provider.comment.call_args.args[1] == f"Closed by the swarm: {COMMIT} landed on dev."


@pytest.mark.feature("direct-fix-waits-without-agent")
def test_the_direct_fix_check_fails_once_the_wait_or_its_close_is_gone() -> None:
    def refuse(*args: Any) -> bool:
        return False

    def release(*args: Any) -> bool:
        return True

    def idle(*args: Any) -> list[str]:
        return []

    check = fresh_proof.CHECKS["direct-fix-waits-alone"]
    assert check is direct_fix_wait.alone and check()
    for name, broken in (("wait_fresh", refuse), ("wait_fresh", release), ("_close_fresh", idle)):
        with patch.object(ready, name, broken):
            assert not check()
