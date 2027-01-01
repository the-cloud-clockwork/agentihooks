"""A fix that landed on dev and lacks only the name of its fresh session check leaves no agent on its task, whether the
agent closes, blocks or parks it, and closes on that check once a planning seat names it."""

import json
import subprocess
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from scripts.inbox.store import InboxStore
from scripts.swarm import (
    change_class,
    cli,
    fresh_proof,
    ledger_events,
    linked_issues,
    name_wait,
    naming,
    ready,
    resolve,
    stack,
)
from scripts.swarm.store import AgentRecord
from tests.helpers.seat import SLUG
from tests.swarm.test_cli import env, run
from tests.swarm.test_done_direct_fix import AGENT, held, judge, seat_state, turn
from tests.swarm.test_park_landed import clean_up, git, landed_tree, swarm_repo
from tests.swarm.test_stack import park, parked
from tests.swarm.test_unmarked_fresh_proof import (
    CHECK,
    CODE,
    COMMIT,
    EARLIER,
    REPO,
    SHA,
    TEXT,
    GitHub,
    github,
    prove,
    seated,
)

_fixture = env, github, landed_tree, parked, seated
SLAVE = f"slave@{SLUG}"
REGISTERED = "scripts/feature_checks/registered"
WAITING = ("open", "", fresh_proof.FRESH, COMMIT)
FIX = {"change": "fix", "repairs": "the close keeps its agent"}
REFUSED = "a block reaches the operator only after the blocker protocol"


@pytest.fixture
def slave(seated: Any) -> InboxStore:  # noqa: F811
    store = seated[0]
    name = "slave@abcdef-0003"
    store.put_agent(SLUG, AgentRecord(name, "slave", "slave", seat=SLAVE, state="working"))
    store.seats.occupy(SLAVE, name, at=2)
    return InboxStore(store.redis)


@pytest.mark.feature("landed-fix-waits-for-name")
@pytest.mark.parametrize("marks", [FIX, {}], ids=["marked", "unmarked"])
def test_done_on_a_landing_with_no_check_name_ends_its_agent_and_waits(
    seated: Any,  # noqa: F811
    github: GitHub,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    marks: dict[str, str],
) -> None:
    store, rows, _ = seated
    rows.rows["t1"].update(marks)
    judge(store, rows, monkeypatch)
    github.landed(SHA, *TEXT, CODE)
    capsys.readouterr()
    assert run("sw", "done", "--commit", COMMIT) == 0, capsys.readouterr().err
    said = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert (said["state"], said["awaiting"], said["pr_url"]) == ("open", fresh_proof.FRESH, COMMIT)
    assert said["next"].startswith("stop now") and "name" in said["next"]
    assert held(rows) == WAITING
    assert rows.rows["t1"]["proof"] == {"evidence": COMMIT}
    assert seat_state(store) == "finished"
    assert store.claimant(SLUG, "t1") is None
    assert store.redis.hget(fresh_proof.PENDING, f"{SLUG}/t1") is None


@pytest.mark.feature("landed-fix-waits-for-name")
def test_the_slave_seat_is_told_once_and_the_named_check_closes_the_task(
    seated: Any,  # noqa: F811
    github: GitHub,  # noqa: F811
    slave: InboxStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def settle(url: str, finished: list[str], view: Any) -> list[str]:
        return []

    monkeypatch.setattr(linked_issues, "settle", settle)
    store, rows, _ = seated
    rows.rows["t1"].update(FIX)
    judge(store, rows, monkeypatch)
    github.landed(SHA, CODE, f"{REGISTERED}/fresh_receipt_rule.py", f"{REGISTERED}/__init__.py")
    github.files[SHA].append({"filename": f"{REGISTERED}/dropped_rule.py", "status": "removed"})
    github.landed(EARLIER, f"{REGISTERED}/earlier_rule.py", f"{REGISTERED}/dropped_rule.py")
    github.landed("c" * 40, f"{REGISTERED}/rule_of_others.py")
    github.history = [
        {"sha": SHA, "commit": {"message": "Free the seat; task t1"}},
        {"sha": "c" * 40, "commit": {"message": "Work of others; task t2"}},
        {"sha": EARLIER, "commit": {"message": "Red first; task t1"}},
    ]
    assert run("sw", "done", "--commit", COMMIT) == 0

    assert [action.partition(":")[0] for action in turn(store, rows)] == [f"told {SLAVE}"]
    (item,) = slave.inbox(SLAVE)
    assert "t1" in item.text and COMMIT in item.text and "fresh_check=" in item.text
    assert "earlier-rule, fresh-receipt-rule" in item.text
    assert not any(name in item.text for name in ("dropped-rule", "rule-of-others", "--init--"))
    github.reads.clear()
    assert turn(store, rows) == []
    assert github.reads == []
    store.redis.delete(store.key(SLUG, name_wait.ASKED, "t1"))
    assert len(turn(store, rows)) == 1
    assert len(slave.inbox(SLAVE)) == 1
    assert held(rows) == WAITING

    rows.rows["t1"][fresh_proof.FIELD] = CHECK
    assert turn(store, rows) == []
    assert json.loads(store.redis.hget(fresh_proof.PENDING, f"{SLUG}/t1"))["check"] == CHECK
    assert held(rows) == WAITING
    prove(store.redis, COMMIT)
    assert turn(store, rows) == ["task t1 done, a fresh session showed its fix"]
    assert held(rows) == ("done", "", "", COMMIT)


@pytest.mark.feature("landed-fix-waits-for-name")
@pytest.mark.parametrize("gone", [False, True], ids=["none-registered", "github-silent"])
def test_the_message_says_when_the_landing_names_no_check(
    seated: Any,  # noqa: F811
    github: GitHub,  # noqa: F811
    slave: InboxStore,
    gone: bool,
) -> None:
    store, rows, _ = seated
    github.landed(SHA, CODE)
    assert run("sw", "done", "--commit", COMMIT) == 0
    github.gone = gone
    assert len(turn(store, rows)) == 1
    (item,) = slave.inbox(SLAVE)
    assert ("could not be read" if gone else "registered no check") in item.text


@pytest.mark.feature("landed-fix-waits-for-name")
def test_only_a_planning_seat_names_the_check_of_a_waiting_task() -> None:
    task = {"id": "t1", "state": "open", "awaiting": fresh_proof.FRESH, "pr_url": COMMIT, **FIX}
    named = {fresh_proof.FIELD: CHECK}
    assert "cannot set fresh_check" in change_class.write_refusal(task, named, AGENT, naming.lane_of)
    assert change_class.write_refusal(task, named, "slave@abcdef-0003", naming.lane_of) == ""


@pytest.fixture
def landing(
    parked: tuple[Any, ...],  # noqa: F811
    landed_tree: tuple[Path, Path, str],  # noqa: F811
    github: GitHub,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[Path, str]:
    """The landed work of t1 on dev of a real repository, its worktree gone, with no dependency open and no check
    named. Gives the repository and the link of its commit."""
    repo, landed = clean_up(landed_tree, monkeypatch)
    row = parked[1].rows["t1"]
    row.pop("depends_on")
    row["issue_url"] = ""
    github.landed(landed, CODE)
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", AGENT)

    def origin(root: str) -> str:
        return f"github.com/{REPO}"

    def message(url: str) -> str:
        return "fix: the parser; task t1" if url.endswith(landed) else ""

    def refusal(store: Any, slug: str, task: dict[str, Any]) -> str:
        return resolve.block_refusal("delegate", slug, task)

    monkeypatch.setattr(cli, "_block_refusal", refusal)
    monkeypatch.setattr(stack, "origin_key", origin)
    monkeypatch.setattr(ledger_events, "landed", message)
    return repo, f"https://github.com/{REPO}/commit/{landed}"


@pytest.mark.feature("landed-fix-waits-for-name")
def test_a_refused_block_of_a_landing_with_no_check_name_ends_its_agent_and_keeps_its_note(
    parked: tuple[Any, ...],  # noqa: F811
    landing: tuple[Path, str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    store, rows = parked[:2]
    capsys.readouterr()
    assert run("sw", "block", "only the check name is missing") == 0, capsys.readouterr().err
    said = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert (said["state"], said["awaiting"], said["pr_url"]) == ("open", fresh_proof.FRESH, landing[1])
    assert held(rows) == ("open", "", fresh_proof.FRESH, landing[1])
    assert rows.rows["t1"]["proof"] == {"evidence": landing[1]}
    assert rows.comments[-1] == (SLUG, "t1", "only the check name is missing", AGENT)
    assert seat_state(store) == "finished"


@pytest.mark.feature("landed-fix-waits-for-name")
def test_a_park_with_no_open_dependency_of_a_landing_with_no_check_name_ends_its_agent_and_keeps_its_handoff(
    parked: tuple[Any, ...],  # noqa: F811
    landing: tuple[Path, str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    store, rows, _, _, doc = parked
    capsys.readouterr()
    assert park(doc) == 0, capsys.readouterr().err
    assert json.loads(capsys.readouterr().out.splitlines()[-1])["awaiting"] == fresh_proof.FRESH
    assert held(rows) == ("open", "", fresh_proof.FRESH, landing[1])
    assert "parked_on" not in rows.rows["t1"]
    assert store.handoff(SLUG, "t1") == doc.read_text()
    assert seat_state(store) == "finished"


@pytest.mark.feature("landed-task-frees-waiters")
def test_a_landing_without_a_check_name_waits_for_it_behind_a_landed_piece(
    parked: tuple[Any, ...],  # noqa: F811
    landing: tuple[Path, str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    rows = parked[1]
    rows.rows["a"].update(state="open", claimed_by="", awaiting=fresh_proof.FRESH, pr_url=COMMIT)
    rows.rows["t1"]["depends_on"] = ["a"]
    capsys.readouterr()
    assert park(parked[4]) == 0, capsys.readouterr().err
    assert held(rows) == ("open", "", fresh_proof.FRESH, landing[1])


@pytest.mark.feature("landed-fix-waits-for-name")
@pytest.mark.parametrize(
    ("marks", "message"),
    [
        ({fresh_proof.FIELD: CHECK}, "fix: the parser; task t1"),
        ({"depends_on": ["a"]}, "fix: the parser; task t1"),
        ({"kind": "ops"}, "fix: the parser; task t1"),
        ({}, ""),
        ({}, None),
    ],
    ids=["named", "open-dependency", "no-proof", "off-dev", "github-silent"],
)
def test_a_refused_block_keeps_its_agent_when_more_than_the_name_is_missing(
    parked: tuple[Any, ...],  # noqa: F811
    landing: tuple[Path, str],
    capsys: pytest.CaptureFixture[str],
    marks: dict[str, Any],
    message: str | None,
) -> None:
    store, rows = parked[:2]
    rows.rows["t1"].update(marks)
    with patch.object(ledger_events, "landed", return_value=message):
        assert run("sw", "block", "waiting") == 1
    assert REFUSED in capsys.readouterr().err
    assert held(rows)[:3] == ("claimed", AGENT, "")
    assert seat_state(store) == "working"


@pytest.mark.feature("landed-fix-waits-for-name")
@pytest.mark.parametrize("left", ["dirty", "commit"])
def test_a_refused_block_keeps_its_agent_while_its_worktree_holds_work_dev_lacks(
    parked: tuple[Any, ...],  # noqa: F811
    landing: tuple[Path, str],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    left: str,
) -> None:
    store, rows = parked[:2]
    top = tmp_path / "worktrees" / "repo" / naming.plain(AGENT)
    git(landing[0], "worktree", "add", "-b", naming.plain(AGENT), str(top), "origin/dev")
    if left == "dirty":
        (top / "task.txt").write_text("unfinished work\n")
    else:
        git(top, "commit", "--allow-empty", "-m", "more work; task t1")
    assert run("sw", "block", "waiting") == 1
    assert REFUSED in capsys.readouterr().err
    assert held(rows)[:3] == ("claimed", AGENT, "")
    assert seat_state(store) == "working"


@pytest.mark.feature("landed-fix-waits-for-name")
def test_the_registered_check_fails_once_the_wait_or_its_message_is_gone() -> None:
    from scripts.feature_checks import landed_fix_name

    check = fresh_proof.CHECKS["landed-fix-waits-for-name"]
    assert check is landed_fix_name.waits and check()

    def refuse(*args: Any) -> bool:
        return False

    def silent(*args: Any) -> list[str]:
        return []

    for module, name, broken in (
        (ready, "wait_fresh", refuse),
        (ready, "_close_fresh", silent),
        (name_wait, "ask", silent),
        (name_wait, "asked", refuse),
    ):
        with patch.object(module, name, broken):
            assert not check()


@pytest.mark.feature("landed-fix-waits-for-name")
def test_a_refused_block_keeps_its_agent_when_dev_cannot_be_fetched(
    parked: tuple[Any, ...],  # noqa: F811
    landing: tuple[Path, str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    empty = tmp_path / "empty"
    subprocess.run(["git", "init", "-q", "-b", "dev", str(empty)], check=True, timeout=10)
    swarm_repo(monkeypatch, empty)
    assert run("sw", "block", "waiting") == 1
    assert REFUSED in capsys.readouterr().err
    assert held(parked[1])[:3] == ("claimed", AGENT, "")
