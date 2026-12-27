"""A close whose answer is lost after the ledger took it is settled from the outcome the ledger saved, and is never applied
twice. The ledger here is the real route code over the test store; only its answers are lost on the way back."""

import importlib
import json
import uuid
from collections.abc import Callable
from typing import Any

import pytest

from scripts.swarm import fresh_proof
from scripts.swarm.ledger_client import LedgerClient, LedgerRefused, LedgerUnreachable
from scripts.swarm.store import SwarmError
from scripts.swarm_ledger import api_service, ledger_workspace, storage
from scripts.tick.adapters import database_ledger, writer_client
from tests.helpers.seat import SLUG, seat_agent
from tests.swarm.test_cli import env, run
from tests.swarm.test_done_direct_fix import AGENT, COMMIT, WAITING, held, landed, seat_state

_fixture = env, landed
TASK = "t1"
DONE = {"state": "done"}
PROVEN = {**DONE, "proof": {"command": "probe", "output": "before 3 after 0"}}
REASON = "tasks/t1 cannot be done without its proof: command, output"
LOST = "the ledger writer took operations and sent no answer"


class Lossy:
    """The in process ledger, which takes every write and loses the answers of the next ``lose`` of them."""

    def __init__(self, answer: Callable[..., dict[str, Any]]) -> None:
        self.answer = answer
        self.lose = 0
        self.sent: list[dict[str, Any]] = []

    def __call__(self, slug: str, path: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        reply = self.answer(slug, path, payload)
        if path != "operations" or payload is None:
            return reply
        self.sent.append(payload)
        if self.lose:
            self.lose -= 1
            raise TimeoutError(LOST)
        return reply

    def operations(self) -> list[tuple[str, str]]:
        """The operation and the id of its one write, for each write sent."""
        return [(payload["operation_id"], payload["ops"][0]["id"]) for payload in self.sent]


@pytest.fixture
def slug(monkeypatch: pytest.MonkeyPatch) -> str:
    """A ledger holding one operations task, whose close needs a proof, claimed by the agent."""
    name = f"close-{uuid.uuid4().hex[:8]}"
    storage.default().create(
        name, {"title": "Close", "overview": "o", "phases": [{"title": "One", "description": "d"}]}
    )
    for hook in ("relay_to_inbox", "doctor_phrase", "deliver_alerts"):
        monkeypatch.setattr(api_service, hook, lambda slug, state: None)
    monkeypatch.setattr("scripts.swarm.store.shared_client", lambda *args, **kwargs: None)
    monkeypatch.setattr("scripts.swarm_ledger.ledger_task_duplicates.find", lambda doc, adds, kind="task": [None])
    task = {"task": TASK, "title": "Probe", "lane": "eng", "phase": "p1", "kind": "ops"}
    LedgerClient().add_task(name, task, by="swarm")
    LedgerClient().update_task(name, TASK, {"state": "claimed", "claimed_by": AGENT})
    return name


@pytest.fixture
def wire(slug: str, monkeypatch: pytest.MonkeyPatch) -> Lossy:
    lossy = Lossy(database_ledger.request)
    monkeypatch.setattr(writer_client, "in_process", lossy)
    return lossy


def close(slug: str, fields: dict[str, Any], by: str = AGENT) -> dict[str, Any]:
    outcome = importlib.import_module("scripts.swarm.close_outcome")
    closed: dict[str, Any] = outcome.close(LedgerClient(), slug, TASK, fields, by)
    return closed


def row(slug: str) -> dict[str, Any]:
    found: dict[str, Any] | None = LedgerClient().task(slug, TASK)
    assert found is not None
    return found


def closings(slug: str) -> int:
    return [event["kind"] for event in LedgerClient().events(slug)].count("task done")


def kept(slug: str) -> bool:
    outcome = importlib.import_module("scripts.swarm.close_outcome")
    return (ledger_workspace.folder(slug, TASK) / outcome.FILE).exists()


@pytest.mark.feature("unanswered-close-settled")
def test_an_accepted_close_whose_answer_was_lost_is_settled_and_applied_once(slug: str, wire: Lossy) -> None:
    wire.lose = 1
    assert close(slug, PROVEN)["state"] == "done"
    assert closings(slug) == 1
    assert len(wire.sent) == 2
    assert len({*wire.operations()}) == 1
    assert not kept(slug)


@pytest.mark.feature("unanswered-close-settled")
def test_a_refused_close_whose_answer_was_lost_stays_open_and_tells_its_reason(slug: str, wire: Lossy) -> None:
    wire.lose = 1
    with pytest.raises(LedgerRefused) as refused:
        close(slug, DONE)
    assert REASON in str(refused.value)
    assert (row(slug)["state"], row(slug)["claimed_by"]) == ("claimed", AGENT)
    assert closings(slug) == 0
    assert len({*wire.operations()}) == 1
    assert not kept(slug)


@pytest.mark.parametrize(("fields", "state"), [(PROVEN, "done"), (DONE, "claimed")], ids=["accepted", "refused"])
@pytest.mark.feature("unanswered-close-settled")
def test_the_same_command_run_again_reads_the_outcome_two_lost_answers_left(
    slug: str, wire: Lossy, fields: dict[str, Any], state: str
) -> None:
    wire.lose = 2
    with pytest.raises(LedgerUnreachable) as lost:
        close(slug, fields)
    assert LOST in str(lost.value)
    assert "run the same command again" in str(lost.value)
    assert len(wire.sent) == 2
    assert kept(slug)
    if state == "done":
        assert close(slug, fields)["state"] == "done"
    else:
        with pytest.raises(LedgerRefused, match="cannot be done without its proof"):
            close(slug, fields)
    assert len(wire.sent) == 3
    assert len({*wire.operations()}) == 1
    assert row(slug)["state"] == state
    assert closings(slug) == (1 if state == "done" else 0)
    assert not kept(slug)


@pytest.mark.feature("unanswered-close-settled")
def test_a_close_the_ledger_answered_is_judged_afresh_when_run_again(slug: str, wire: Lossy) -> None:
    for _ in range(2):
        with pytest.raises(LedgerRefused):
            close(slug, DONE)
    assert len({*wire.operations()}) == 2


@pytest.mark.parametrize(
    ("fields", "by"), [(PROVEN, AGENT), (DONE, "engineer@a1b2c3-0002")], ids=["another-proof", "another-agent"]
)
@pytest.mark.feature("unanswered-close-settled")
def test_a_kept_operation_serves_only_the_agent_and_the_close_that_left_it(
    slug: str, wire: Lossy, fields: dict[str, Any], by: str
) -> None:
    wire.lose = 2
    with pytest.raises(LedgerUnreachable):
        close(slug, DONE)
    if fields == PROVEN:
        assert close(slug, fields, by)["state"] == "done"
    else:
        with pytest.raises(LedgerRefused):
            close(slug, fields, by)
    assert len({*wire.operations()}) == 2


@pytest.mark.feature("unanswered-close-settled")
def test_a_close_saved_without_an_answer_is_read_before_a_different_one_is_sent(slug: str, wire: Lossy) -> None:
    wire.lose = 2
    with pytest.raises(LedgerUnreachable):
        close(slug, PROVEN)
    assert close(slug, {**DONE, "proof": {"command": "other", "output": "other"}})["proof"] == PROVEN["proof"]
    assert len({*wire.operations()}) == 1
    assert closings(slug) == 1
    assert not kept(slug)


@pytest.mark.feature("unanswered-close-settled")
def test_a_different_close_that_meets_silence_again_keeps_the_first_one(slug: str, wire: Lossy) -> None:
    wire.lose = 4
    for fields in (PROVEN, DONE):
        with pytest.raises(LedgerUnreachable):
            close(slug, fields)
    assert kept(slug)
    assert close(slug, DONE)["proof"] == PROVEN["proof"]
    assert len({*wire.operations()}) == 1
    assert closings(slug) == 1


@pytest.mark.feature("unanswered-close-settled")
def test_a_saved_close_whose_receipt_is_gone_is_not_applied_twice(
    slug: str, wire: Lossy, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("scripts.swarm_ledger.api.receipts.LIMIT", 1)
    wire.lose = 2
    with pytest.raises(LedgerUnreachable):
        close(slug, PROVEN)
    LedgerClient().update_task(slug, TASK, {"branch": "a"}, by="swarm")
    assert close(slug, PROVEN)["state"] == "done"
    assert closings(slug) == 1


@pytest.mark.parametrize("left", ["", "[]", "{}", "{"], ids=["empty", "list", "no-operation", "torn"])
@pytest.mark.feature("unanswered-close-settled")
def test_an_unreadable_kept_operation_is_sent_as_a_new_one(slug: str, wire: Lossy, left: str) -> None:
    outcome = importlib.import_module("scripts.swarm.close_outcome")
    folder = ledger_workspace.folder(slug, TASK)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / outcome.FILE).write_text(left)
    assert close(slug, PROVEN)["state"] == "done"
    assert not (folder / outcome.FILE).exists()


@pytest.mark.feature("unanswered-close-settled")
def test_a_write_outside_a_close_keeps_an_operation_of_its_own(slug: str, wire: Lossy) -> None:
    close(slug, PROVEN)
    LedgerClient().update_task(slug, TASK, {"branch": "a"}, by="swarm")
    LedgerClient().update_task(slug, TASK, {"branch": "b"}, by="swarm")
    assert len({*wire.operations()}) == 3
    assert row(slug)["branch"] == "b"


def losing_once(rows: Any, monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Lose the first answer of the ledger behind ``rows``, after it took the write, and return the writes it took."""
    written, taken = rows.update_task, []

    def update_task(slug: str, task_id: str, fields: dict[str, Any], **guards: Any) -> Any:
        taken.append(fields)
        refused, answer = None, None
        try:
            answer = written(slug, task_id, fields, **guards)
        except SwarmError as exc:
            refused = exc
        if len(taken) == 1:
            raise LedgerUnreachable(f"ledger {slug}: ledger server not answering: {LOST}")
        if refused:
            raise refused
        return answer

    monkeypatch.setattr(rows, "update_task", update_task)
    return taken


@pytest.mark.feature("unanswered-close-settled")
def test_swarm_done_ends_its_agent_when_the_answer_of_an_accepted_close_was_lost(
    env: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store, rows, _ = env
    run("sw", "create", "--repo", "/repo")
    seat_agent(store, rows, SLUG, TASK)
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", AGENT)
    taken = losing_once(rows, monkeypatch)
    assert run("sw", "done", "--pr", "https://github.com/o/r/pull/9") == 0
    assert held(rows)[0] == "done"
    assert seat_state(store) == "finished"
    assert store.claimant(SLUG, TASK) is None
    assert len(taken) == 2


@pytest.mark.feature("unanswered-close-settled")
def test_swarm_done_leaves_a_landed_fix_to_its_check_when_the_answer_was_lost(
    landed: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store, rows, _ = landed
    losing_once(rows, monkeypatch)
    assert run("sw", "done", "--commit", COMMIT) == 0
    assert held(rows) == WAITING
    assert seat_state(store) == "finished"
    assert json.loads(store.redis.hget(fresh_proof.PENDING, f"{SLUG}/{TASK}"))["pr_url"] == COMMIT
