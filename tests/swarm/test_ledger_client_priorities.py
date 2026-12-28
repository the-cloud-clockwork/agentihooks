from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.swarm import ledger_client


@pytest.fixture
def sent(monkeypatch):
    ops = []

    def call(slug, batch):
        ops.extend((slug, op) for op in batch)
        return {"rejected": []}

    monkeypatch.setattr(ledger_client, "_ledger", lambda: SimpleNamespace(call=call))
    return ops


def without_id(sent):
    return [(slug, {k: v for k, v in op.items() if k != "id"}) for slug, op in sent]


def test_clear_priority_sends_its_reason_as_the_swarm(sent):
    ledger_client.LedgerClient().clear_priority("demo", "pr-1", "its item is done")
    assert without_id(sent) == [
        ("demo", {"op": "priority_clear", "by": "swarm", "target": "pr-1", "reason": "its item is done"})
    ]
    assert sent[0][1]["id"].startswith("priority_clear-")


@pytest.mark.feature("priorities-sweep-budget")
def test_clear_priorities_sends_every_clear_as_the_swarm_in_bounded_batches(monkeypatch: pytest.MonkeyPatch) -> None:
    batches: list[tuple[str, list[dict[str, object]]]] = []

    def call(slug: str, batch: list[dict[str, object]]) -> dict[str, list[object]]:
        batches.append((slug, batch))
        return {"rejected": []}

    monkeypatch.setattr(ledger_client, "_ledger", lambda: SimpleNamespace(call=call))
    count = ledger_client.OPS_LIMIT + 1
    ledger_client.LedgerClient().clear_priorities("demo", [(f"pr-{n}", "its item is done") for n in range(count)])
    assert [len(batch) for _, batch in batches] == [ledger_client.OPS_LIMIT, 1]
    ops = [op for _, batch in batches for op in batch]
    assert {slug for slug, _ in batches} == {"demo"}
    assert [op["target"] for op in ops] == [f"pr-{n}" for n in range(count)]
    assert {(op["op"], op["by"], op["reason"]) for op in ops} == {("priority_clear", "swarm", "its item is done")}


def test_clear_priorities_with_nothing_to_clear_writes_nothing(sent: list[tuple[str, dict[str, object]]]) -> None:
    ledger_client.LedgerClient().clear_priorities("demo", [])
    assert sent == []


@pytest.mark.feature("priority-clear-before-comment")
def test_a_blocked_tasks_comment_and_the_clear_of_the_ask_it_becomes_go_in_one_write(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    writes: list[list[tuple[str, str]]] = []

    def call(slug: str, batch: list[dict[str, Any]]) -> dict[str, Any]:
        writes.append([(op["op"], op.get("thread") or op["target"]) for op in batch])
        return {"rejected": [op["id"] for op in batch]}

    monkeypatch.setattr(ledger_client, "_ledger", lambda: SimpleNamespace(call=call, Missing=ledger_client.LedgerGone))
    ledger_client.LedgerClient().comment_cleared("demo", "tasks/t1", "Priority cleared by the swarm: ok.", "ok")
    assert writes == [[("add", "tasks/t1/comments"), ("priority_clear", "tasks/t1")]]
    assert "the ledger refused it" in capsys.readouterr().err


def answered(
    monkeypatch: pytest.MonkeyPatch, answer: Callable[[list[dict[str, Any]]], dict[str, Any]], limit: int
) -> list[list[str]]:
    """The targets of each write sent, every write answered by ``answer`` and holding at most ``limit`` clears."""
    writes: list[list[str]] = []

    def call(slug: str, batch: list[dict[str, Any]]) -> dict[str, Any]:
        writes.append([op["target"] for op in batch])
        return answer(batch)

    monkeypatch.setattr(ledger_client, "OPS_LIMIT", limit)
    monkeypatch.setattr(ledger_client, "_ledger", lambda: SimpleNamespace(call=call, Missing=ledger_client.LedgerGone))
    return writes


def refusing(target: str) -> Callable[[list[dict[str, Any]]], dict[str, Any]]:
    def answer(batch: list[dict[str, Any]]) -> dict[str, Any]:
        refused = [op["id"] for op in batch if op["target"] == target]
        return {"rejected": refused, "_meta": {"warnings": ["nothing waits there"] if refused else []}}

    return answer


CLEARS = [("pr-0", "its item is done"), ("pr-1", "its item is done"), ("pr-2", "its item is done")]


@pytest.mark.feature("priorities-sweep-past-refusal")
@pytest.mark.parametrize(("limit", "writes"), [(1, [["pr-0"], ["pr-1"], ["pr-2"]]), (2, [["pr-0", "pr-1"], ["pr-2"]])])
def test_clears_after_a_refused_one_are_still_sent_and_only_it_is_named(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], limit: int, writes: list[list[str]]
) -> None:
    sent = answered(monkeypatch, refusing("pr-0"), limit)
    assert ledger_client.LedgerClient().clear_priorities("demo", CLEARS) == {"pr-0"}
    assert sent == writes
    assert capsys.readouterr().err == (
        "priority pr-0 not cleared, the ledger refused it: ledger demo refused: nothing waits there\n"
    )


@pytest.mark.feature("priorities-sweep-past-refusal")
def test_a_write_refused_whole_names_each_of_its_clears_and_the_next_write_goes_out(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def answer(batch: list[dict[str, Any]]) -> dict[str, Any]:
        if batch[0]["target"] == "pr-0":
            raise SystemExit("server refused: 403 not yours")
        return {"rejected": []}

    sent = answered(monkeypatch, answer, 2)
    assert ledger_client.LedgerClient().clear_priorities("demo", CLEARS) == {"pr-0", "pr-1"}
    assert sent == [["pr-0", "pr-1"], ["pr-2"]]
    assert capsys.readouterr().err == (
        "priority pr-0, pr-1 not cleared, the ledger refused it: ledger demo: server refused: 403 not yours\n"
    )


@pytest.mark.feature("priorities-sweep-past-refusal")
def test_an_outage_ends_the_clears_at_the_write_that_met_it(monkeypatch: pytest.MonkeyPatch) -> None:
    def answer(batch: list[dict[str, Any]]) -> dict[str, Any]:
        raise SystemExit("ledger server not answering on http://ledger: refused")

    sent = answered(monkeypatch, answer, 1)
    with pytest.raises(ledger_client.LedgerUnreachable, match="not answering"):
        ledger_client.LedgerClient().clear_priorities("demo", CLEARS)
    assert sent == [["pr-0"]]


def test_comment_item_posts_on_the_item_thread(sent):
    ledger_client.LedgerClient().comment_item("demo", "followups/f1", "Cleared.")
    assert without_id(sent) == [
        ("demo", {"op": "add", "by": "swarm", "thread": "followups/f1/comments", "text": "Cleared."})
    ]


def test_notice_posts_an_appended_swarm_comment_on_the_task(sent):
    ledger_client.LedgerClient().notice("demo", "t1", "Queued again.")
    assert without_id(sent) == [
        ("demo", {"op": "add", "by": "swarm", "thread": "tasks/t1/comments", "text": "Queued again.", "notice": True})
    ]


def test_mark_done_sets_the_done_flag(sent):
    ledger_client.LedgerClient().mark_done("demo", "followups/f1")
    assert without_id(sent) == [("demo", {"op": "set", "by": "swarm", "path": "followups/f1/done", "value": True})]


def test_answer_as_operator_carries_no_author(sent):
    ledger_client.LedgerClient().answer_as_operator("demo", "questions/q1", "Use the small one.")
    assert without_id(sent) == [("demo", {"op": "add", "thread": "questions/q1/answers", "text": "Use the small one."})]


@pytest.mark.parametrize("flag", [{}, {"needs_operator": True}])
def test_followup_flags_the_item_for_the_operator_only_when_asked(sent, flag):
    ledger_client.LedgerClient().followup("demo", "Pick a port.", **flag)
    [(slug, op)] = without_id(sent)
    op.pop("text")
    assert (slug, op) == ("demo", {"op": "add_item", "by": "swarm", "list": "followups", **flag})


def test_an_agent_followup_is_written_as_that_agent(sent):
    ledger_client.LedgerClient().followup("demo", "Cut from the plan: a generator", by="engineer@1-1")
    assert without_id(sent) == [
        (
            "demo",
            {"op": "add_item", "by": "engineer@1-1", "list": "followups", "text": "Cut from the plan: a generator"},
        )
    ]
