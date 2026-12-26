"""An operations or tune task that landed by a commit closes through swarm done, and a fix still needs its fresh
receipt."""

import json
from typing import Any

import pytest

from scripts.swarm import cli, fresh_proof
from scripts.swarm.ledger_events import PullRequest
from tests.helpers.seat import SLUG, seat_agent
from tests.swarm.test_cli import env, run
from tests.swarm.test_done_direct_fix import judge, turn

_fixture = env
COMMIT = f"https://github.com/o/r/commit/{'a' * 40}"
PULL = "https://github.com/o/r/pull/9"
PROOF = ("--command", "probe", "--output", "two accounts")
CHECK = "fresh-receipt-rule"
WAYS = pytest.mark.parametrize(
    ("recorded", "flags"), [("", ("--commit", COMMIT)), (COMMIT, ())], ids=["given", "recorded"]
)


@pytest.fixture(params=["ops", "tune"])
def ops(request: pytest.FixtureRequest, env: Any, monkeypatch: pytest.MonkeyPatch) -> Any:  # noqa: F811
    store, rows, _ = env
    run("sw", "create", "--repo", "/repo")
    seat_agent(store, rows, SLUG, "t1")
    seat_agent(store, rows, SLUG, "t2")
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", "engineer@a1b2c3-0001")
    rows.rows["t1"]["kind"] = request.param
    rows.on_dev = {COMMIT: "Repair the accounts; task t1"}

    def landed(url: str) -> str:
        return rows.on_dev.get(url, "")

    def view(url: str) -> PullRequest | None:
        return rows.pulls.get(url)

    monkeypatch.setattr(cli.ledger_events, "landed", landed)
    monkeypatch.setattr(cli.ledger_events, "view", view)
    return env


@pytest.mark.feature("ops-landing-closes-its-task")
@WAYS
def test_an_operations_fix_closes_on_its_commit_once_a_fresh_session_showed_it(
    ops: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], recorded: str, flags: tuple[str, ...]
) -> None:
    store, rows, _ = ops
    rows.rows["t1"].update({fresh_proof.FIELD: CHECK, "pr_url": recorded})
    judge(store, rows, monkeypatch)
    row = rows.rows["t1"]
    capsys.readouterr()
    assert run("sw", "done", *flags, *PROOF) == 0
    assert json.loads(capsys.readouterr().out.splitlines()[-1])["awaiting"] == fresh_proof.FRESH
    assert json.loads(store.redis.hget(fresh_proof.PENDING, f"{SLUG}/t1"))["pr_url"] == COMMIT
    assert (row["state"], row["claimed_by"]) == ("open", "")
    receipt = {"passed": True, "check": CHECK, "pr_url": COMMIT, "started_ms": 2, "published_ms": 1}
    store.redis.hset(fresh_proof.RECEIPTS, f"{SLUG}/t1", json.dumps(receipt))
    assert "a fresh session showed its fix" in turn(store, rows)[0]
    assert (row["state"], row["pr_url"]) == ("done", COMMIT)
    assert row["proof"] == {"command": "probe", "output": "two accounts", "evidence": COMMIT}


@pytest.mark.feature("ops-landing-closes-its-task")
@WAYS
def test_an_operations_task_stays_open_while_dev_lacks_its_commit(
    ops: Any, capsys: pytest.CaptureFixture[str], recorded: str, flags: tuple[str, ...]
) -> None:
    rows = ops[1]
    rows.rows["t1"]["pr_url"] = recorded
    rows.on_dev = {}
    capsys.readouterr()
    assert run("sw", "done", *flags, *PROOF) == 1
    assert f"commit {COMMIT} is not on dev" in capsys.readouterr().err
    assert rows.rows["t1"]["state"] == "claimed"


@pytest.mark.feature("ops-landing-closes-its-task")
@WAYS
def test_an_operations_task_with_a_commit_still_needs_its_command_and_output(
    ops: Any, capsys: pytest.CaptureFixture[str], recorded: str, flags: tuple[str, ...]
) -> None:
    ops[1].rows["t1"]["pr_url"] = recorded
    capsys.readouterr()
    assert run("sw", "done", *flags) == 1
    assert "give --command, --output" in capsys.readouterr().err


@pytest.mark.feature("ops-landing-closes-its-task")
def test_a_commit_never_closes_an_operations_task_past_its_open_pull_request(
    ops: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    rows = ops[1]
    rows.rows["t1"]["pr_url"] = PULL
    rows.pulls[PULL] = PullRequest("OPEN", None, 1, False)
    capsys.readouterr()
    assert run("sw", "done", "--commit", COMMIT, *PROOF) == 1
    assert f"pull request {PULL} is open, not merged" in capsys.readouterr().err
    rows.pulls[PULL] = PullRequest("MERGED", 1, 1, False)
    assert run("sw", "done", "--commit", COMMIT, *PROOF) == 0
    assert rows.rows["t1"]["state"] == "done"


@pytest.mark.feature("ops-landing-closes-its-task")
def test_a_code_task_closes_on_its_commit_whatever_pull_request_it_records(ops: Any) -> None:
    rows = ops[1]
    rows.rows["t1"].update(kind="code", pr_url=PULL, proof={"command": "probe"})
    rows.pulls[PULL] = PullRequest("OPEN", None, 1, False)
    assert run("sw", "done", "--commit", COMMIT) == 0
    assert rows.rows["t1"]["state"] == "done"
    assert rows.rows["t1"]["proof"] == {"evidence": COMMIT}


@pytest.mark.feature("ops-landing-closes-its-task")
def test_an_operations_task_that_files_its_fix_reads_no_recorded_commit(ops: Any) -> None:
    rows = ops[1]
    rows.rows["t1"]["pr_url"] = COMMIT
    rows.on_dev = {}
    assert run("sw", "done", *PROOF, "--filed", "f1") == 0
    assert rows.rows["t1"]["state"] == "done"


@pytest.mark.feature("ops-landing-closes-its-task")
@WAYS
def test_an_operations_task_closes_on_the_command_and_output_it_already_carries(
    ops: Any, recorded: str, flags: tuple[str, ...]
) -> None:
    row = ops[1].rows["t1"]
    row.update(pr_url=recorded, proof={"command": "probe", "output": "two accounts"})
    assert run("sw", "done", *flags) == 0
    assert row["state"] == "done"
    assert row["proof"] == {"command": "probe", "output": "two accounts", "evidence": COMMIT}
