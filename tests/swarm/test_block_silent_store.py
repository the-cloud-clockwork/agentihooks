"""A block whose task is saved ends well when the message server misses an answer, and names what is left of it."""

import json
import time
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.inbox.store import InboxStore
from scripts.storage.errors import NotPermitted, StoreError, StoreSilent
from scripts.swarm import cli, dev_red, prerequisite_wait, trace_plan, waits
from scripts.swarm.store import RedisStore, SwarmError
from scripts.swarm_ledger import workflow_task
from tests.helpers.seat import SLUG, seat_agent
from tests.swarm import test_close_silent_store as close
from tests.swarm.test_cli import env, run
from tests.swarm.test_done_direct_fix import AGENT, seat_state

_fixture = env
NOTE = "waits on t2"
AGAIN = "run this block again"
REOPEN, REFUND = "the reopening record", "the refund"
STEPS = {
    REOPEN: (prerequisite_wait, "hold"),
    close.SEAT: (RedisStore, "put_agent"),
    close.NOTICES: (waits, "settle_notices"),
    close.MAIL: (InboxStore, "withdraw"),
}
MISSED = [(step, error) for step in STEPS for error in close.ERRORS]


@pytest.fixture
def naps(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The pauses of the command, none of them waited for."""
    taken: list[float] = []
    monkeypatch.setattr(time, "sleep", taken.append)
    return taken


@pytest.fixture
def held(env: Any, monkeypatch: pytest.MonkeyPatch) -> Any:  # noqa: F811
    """An agent on t1, which depends on the open t2, with an open item of a peer and the notice of an ended wait."""
    store, rows, _ = env
    run(SLUG, "create", "--repo", "/repo")
    agent = seat_agent(store, rows, SLUG, "t1")
    peer = seat_agent(store, rows, SLUG, "t2").name
    rows.rows["t1"]["depends_on"] = ["t2"]
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", AGENT)
    for step, target in {**STEPS, REFUND: (RedisStore, "refund_held_claim")}.items():
        monkeypatch.setitem(close.STEPS, step, target)
    inbox = InboxStore(store.redis)
    notice = inbox.send(waits.SENDER, agent.seat, "Your wait on task t2 has ended. Pick task t1 back up: go on")
    item = inbox.send(peer, AGENT, "contract confirmed")
    return SimpleNamespace(store=store, rows=rows, agent=agent, inbox=inbox, peer=peer, item=item, notice=notice)


def states(held: Any) -> tuple[Any, ...]:
    """The task, the seat, the claim, the item and the notice of the agent, and whether the task will reopen."""
    record = held.store.redis.hget(prerequisite_wait.key(SLUG), "t1")
    mail = (held.inbox.get(held.item.id).state, held.inbox.get(held.notice.id).state)
    claim = held.store.claimant(SLUG, "t1")
    return held.rows.rows["t1"]["state"], seat_state(held.store), claim, *mail, record is not None


DONE = ("blocked", "finished", None, "cancelled", "done", True)


@pytest.mark.feature("block-survives-silent-store")
@pytest.mark.parametrize("step, error", MISSED)
def test_a_step_the_server_missed_once_is_tried_again_and_nothing_is_left(
    held: Any,
    naps: list[float],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    step: str,
    error: StoreError,
) -> None:
    tries = close.missed(monkeypatch, step, error, 1)
    capsys.readouterr()
    assert run(SLUG, "block", NOTE) == 0
    assert len(tries) >= 2 and len(naps) == 1
    after = "stop now; the swarm closes this session"
    assert close.said(capsys) == {"task": "t1", "state": "blocked", "next": after}
    assert states(held) == DONE
    assert len(close.told(held)) == 1


@pytest.mark.feature("block-survives-silent-store")
@pytest.mark.parametrize("step", STEPS)
def test_a_step_the_server_never_answered_is_named_and_the_other_steps_still_run(
    held: Any,
    naps: list[float],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    step: str,
) -> None:
    close.missed(monkeypatch, step, StoreSilent("no answer"), None)
    close.no_time(monkeypatch)
    capsys.readouterr()
    assert run(SLUG, "block", NOTE) == 0
    answer = close.said(capsys)
    named = [name for name in (close.SEAT, close.NOTICES, close.MAIL) if name in answer["left"]]
    assert named == ([] if step == REOPEN else [step])
    assert (AGAIN in answer["left"]) is (step == REOPEN)
    assert ("next pass" in answer["left"]) is (step != REOPEN)
    assert answer["next"].startswith("stop now") and naps == []
    task, seat, _, item, notice, reopens = states(held)
    assert task == "blocked"
    assert (seat == "finished") is (step != close.SEAT)
    assert (item == "pending") is (step == close.MAIL)
    assert (notice == "pending") is (step == close.NOTICES)
    assert reopens is (step != REOPEN)


@pytest.mark.feature("block-survives-silent-store")
def test_a_server_silent_for_every_step_is_told_in_one_line(
    held: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for step in STEPS:
        close.missed(monkeypatch, step, StoreSilent("no answer"), None)
    close.no_time(monkeypatch)
    capsys.readouterr()
    assert run(SLUG, "block", NOTE) == 0
    left = close.said(capsys)["left"]
    assert AGAIN in left and all(name in left for name in (close.SEAT, close.NOTICES, close.MAIL))


@pytest.mark.feature("block-survives-silent-store")
def test_a_block_whose_note_names_nothing_to_wait_for_promises_no_reopening(
    held: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    close.missed(monkeypatch, REOPEN, StoreSilent("no answer"), None)
    close.no_time(monkeypatch)
    capsys.readouterr()
    assert run(SLUG, "block", "needs a login") == 0
    assert "left" not in close.said(capsys)


@pytest.mark.feature("block-survives-silent-store")
def test_the_same_block_again_finishes_what_a_silent_server_left(
    held: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    with monkeypatch.context() as silent:
        for step in (REOPEN, close.MAIL):
            close.missed(silent, step, StoreSilent("no answer"), None)
        close.no_time(silent)
        assert run(SLUG, "block", NOTE) == 0
    assert states(held) == ("blocked", "finished", None, "pending", "done", False)
    capsys.readouterr()
    assert run(SLUG, "block", NOTE) == 0
    assert "left" not in close.said(capsys)
    assert states(held) == DONE
    assert len(close.told(held)) == 1
    held.rows.rows["t2"]["state"] = "done"
    assert len(prerequisite_wait.reopen_pass(SLUG, held.store, held.rows, held.rows.rows)) == 1


@pytest.mark.feature("block-survives-silent-store")
def test_a_second_block_settles_nothing_twice(held: Any) -> None:
    def traces() -> tuple[Any, ...]:
        histories = [held.inbox.history(entry.id) for entry in (held.item, held.notice)]
        record = held.store.redis.hget(prerequisite_wait.key(SLUG), "t1")
        return histories, close.told(held), record, held.store.seats.exit_of(AGENT), states(held)

    assert run(SLUG, "block", NOTE) == 0
    first = traces()
    assert first[-1] == DONE
    assert run(SLUG, "block", NOTE) == 0
    assert traces() == first


@pytest.mark.feature("block-survives-silent-store")
@pytest.mark.parametrize("error", [*close.ERRORS, SwarmError("the ledger is not answering")])
@pytest.mark.parametrize("saving", ["the red run", "the task"])
def test_a_block_whose_task_is_not_saved_is_an_error_and_settles_nothing(
    held: Any,
    naps: list[float],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    saving: str,
    error: Exception,
) -> None:
    def refuse(*args: Any, **kwargs: Any) -> None:
        raise error

    owner, name = (dev_red, "hold") if saving == "the red run" else (held.rows, "update_task")
    monkeypatch.setattr(owner, name, refuse)
    before = states(held)
    capsys.readouterr()
    if isinstance(error, StoreError):
        with pytest.raises(type(error)):
            run(SLUG, "block", NOTE)
    else:
        assert run(SLUG, "block", NOTE) == 1
    assert (capsys.readouterr().out, naps) == ("", [])
    assert states(held) == before
    assert before == ("claimed", "working", AGENT, "pending", "pending", False)


@pytest.mark.feature("block-survives-silent-store")
def test_any_other_error_after_the_save_still_ends_the_block(
    held: Any, naps: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    close.missed(monkeypatch, close.MAIL, NotPermitted("refused"), None)
    with pytest.raises(NotPermitted):
        run(SLUG, "block", NOTE)
    assert naps == []


@pytest.mark.feature("block-survives-silent-store")
@pytest.mark.parametrize("times", [1, None])
def test_a_red_dev_block_never_frees_the_claim_before_its_refund_is_taken(
    held: Any,
    naps: list[float],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    times: int | None,
) -> None:
    lives = held.store.claims(SLUG, "t1")
    with monkeypatch.context() as silent:
        close.missed(silent, REFUND, StoreSilent("no answer"), times)
        if times is None:
            close.no_time(silent)
        left = cli.block_agent(held.store, SLUG, held.agent, NOTE, held.rows, 41)
    if times is None:
        assert close.SEAT in left["left"]
        assert (held.store.claimant(SLUG, "t1"), held.store.claims(SLUG, "t1")) == (AGENT, lives)
        assert cli.block_agent(held.store, SLUG, held.agent, NOTE, held.rows, 41) == {}
    else:
        assert left == {}
    assert (held.store.claimant(SLUG, "t1"), held.store.claims(SLUG, "t1")) == (None, lives - 1)


@pytest.mark.feature("block-survives-silent-store")
@pytest.mark.parametrize("command", ["trace-plan", "workflow"])
def test_the_other_commands_that_block_a_task_name_what_is_left(
    held: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], command: str
) -> None:
    close.missed(monkeypatch, close.MAIL, StoreSilent("no answer"), None)
    close.no_time(monkeypatch)

    def failed(*args: Any) -> tuple[dict[str, Any], bool]:
        return {"verdict": trace_plan.FAIL}, True

    def report(task: str, record: dict[str, Any], block: bool) -> dict[str, Any]:
        return {"task": task, "verdict": record["verdict"], "blocked": block}

    def note(_: Any) -> str:
        return NOTE

    monkeypatch.setattr(trace_plan, "run", failed)
    monkeypatch.setattr(trace_plan, "block_note", note)
    monkeypatch.setattr(trace_plan, "report", report)
    monkeypatch.setattr(workflow_task, "exhausted_notes", note)
    capsys.readouterr()
    if command == "trace-plan":
        assert run(SLUG, "trace-plan") == 0
    else:
        row = held.rows.rows["t1"]
        assert cli._workflow_proof(held.store, SLUG, held.agent, held.rows, row) is None  # pyright: ignore[reportPrivateUsage]
    assert close.MAIL in json.loads(capsys.readouterr().out)["left"]
    assert held.rows.rows["t1"]["state"] == "blocked"
