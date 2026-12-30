"""A troubleshoot task closes as refuted only with its evidence link and a judge who does not hold it."""

from typing import Any

import pytest

from scripts.swarm_ledger import ledger_tasks
from scripts.swarm_ledger.ledger_core import Context

LINK = "https://github.com/o/r/issues/7"
OTHER = "https://github.com/o/r/issues/77"
HOLDER, ENGINEER = "engineer@a1b2c3-0001", "engineer@a1b2c3-0002"
SLAVE, MASTER = "slave@a1b2c3-0003", "master@a1b2c3-0004"
REFUTED = {"refuted": "the queue lost nothing", "evidence": LINK}
SAID = f"Cause refuted: the log shows every message, {LINK}."
STANDS = "Cause stands: the log covers one hour only"
Entry = dict[str, Any]


def comment(by: str, text: str = SAID, **fields: Any) -> Entry:
    return {"by": by, "at": 1, "text": text, **fields}


def ledger(*comments: Entry, **fields: Any) -> dict[str, Any]:
    thread = [{"id": f"c{n}", **entry} for n, entry in enumerate(comments)]
    task = {"id": "t1", "title": "a", "lane": "eng", "kind": "troubleshoot", "state": "claimed", "claimed_by": HOLDER}
    return {"phases": [], "tasks": [{**task, "comments": thread, **fields}]}


def update(doc: dict[str, Any], by: str = HOLDER, /, **fields: Any) -> tuple[bool, str]:
    op = {"op": "task_update", "id": "u1", "by": by, "item": "tasks/t1", "fields": fields}
    ledger_tasks.check(op)
    ctx = Context({"rev": 0, "stamps": {}}, 1)
    return ledger_tasks.apply(doc, op, ctx), "; ".join(ctx.refused)


def close(doc: dict[str, Any], **proof: str) -> tuple[bool, str]:
    return update(doc, state="done", proof=proof or REFUTED)


def refusal(doc: dict[str, Any], **proof: str) -> str:
    applied, reason = close(doc, **proof)
    assert applied is False
    assert (doc["tasks"][0]["state"], doc["tasks"][0].get("proof")) == ("claimed", None)
    return reason


def closed(*comments: Entry, **fields: Any) -> dict[str, Any]:
    doc = ledger(*(comments or (comment(SLAVE),)), **fields)
    assert close(doc) == (True, "")
    return doc


@pytest.mark.feature("refuted-close-needs-judge")
@pytest.mark.parametrize("proof", [{"fix": LINK}, {"filed": "t9"}])
def test_a_fix_and_a_filed_close_need_no_judge(proof: dict[str, str]) -> None:
    proof = {"root_cause": "the timer", "evidence": "the log of the run", **proof}
    doc = ledger()
    assert close(doc, **proof) == (True, "")
    assert (doc["tasks"][0]["state"], doc["tasks"][0]["proof"]) == ("done", proof)


@pytest.mark.feature("refuted-close-needs-judge")
@pytest.mark.parametrize("missing", [{}, {"fix": " "}])
def test_a_close_with_neither_fix_nor_filed_is_refused_as_before(missing: dict[str, str]) -> None:
    reason = refusal(ledger(comment(SLAVE)), root_cause="the timer", evidence=LINK, **missing)
    assert reason == "tasks/t1 cannot be done without its proof: fix or filed"


@pytest.mark.feature("refuted-close-needs-judge")
@pytest.mark.parametrize("evidence", ["", "the log of the run", f"{LINK} and {OTHER}"])
def test_a_refuted_close_without_one_evidence_link_is_refused(evidence: str) -> None:
    reason = refusal(ledger(comment(SLAVE)), refuted="nothing lost", evidence=evidence)
    assert reason == "tasks/t1 cannot be done without its proof: evidence"


@pytest.mark.feature("refuted-close-needs-judge")
@pytest.mark.parametrize("judge", [SLAVE, MASTER, "operator"])
def test_a_judge_who_does_not_hold_the_task_is_stored_with_the_close(judge: str) -> None:
    doc = closed(comment(judge))
    assert (doc["tasks"][0]["state"], doc["tasks"][0]["done"]) == ("done", True)
    assert doc["tasks"][0]["proof"] == {**REFUTED, "judged_by": judge}


@pytest.mark.feature("refuted-close-needs-judge")
def test_a_judge_may_write_the_link_in_the_case_and_place_they_like() -> None:
    assert closed(comment(SLAVE, f" cause Refuted: ({LINK}) shows it"))["tasks"][0]["proof"]["judged_by"] == SLAVE


@pytest.mark.feature("refuted-close-needs-judge")
def test_a_link_that_ends_in_a_bracket_is_the_same_link() -> None:
    link = "https://example.com/wiki/Queue_(data)"
    doc = ledger(comment(SLAVE, f"Cause refuted: {link} shows it"))
    assert close(doc, refuted="nothing lost", evidence=link) == (True, "")


@pytest.mark.feature("refuted-close-needs-judge")
@pytest.mark.parametrize(
    "thread",
    [
        [],
        [comment(HOLDER)],
        [comment(ENGINEER)],
        [comment("swarm")],
        [comment(SLAVE, f"I looked at {LINK}")],
        [comment(SLAVE, "", deleted=True)],
    ],
)
def test_a_close_no_judge_refuted_is_refused(thread: list[Entry]) -> None:
    reason = refusal(ledger(*thread))
    assert reason.startswith("tasks/t1 cannot close as refuted: ")
    assert f"Cause refuted: {LINK}" in reason


@pytest.mark.feature("refuted-close-needs-judge")
@pytest.mark.parametrize("said", [f"Cause refuted: {OTHER}", "Cause refuted: it lost nothing"])
def test_a_judgement_on_another_link_is_refused(said: str) -> None:
    reason = refusal(ledger(comment(SLAVE, said)))
    assert f"{SLAVE} refuted it without the evidence link {LINK}" in reason


@pytest.mark.feature("refuted-close-needs-judge")
def test_the_newest_judgement_decides() -> None:
    reason = refusal(ledger(comment(SLAVE), comment(MASTER, STANDS)))
    assert f"{MASTER} said Cause stands:" in reason
    assert closed(comment(MASTER, STANDS), comment(SLAVE))["tasks"][0]["proof"]["judged_by"] == SLAVE
    assert closed(comment(SLAVE), comment(HOLDER, STANDS))["tasks"][0]["proof"]["judged_by"] == SLAVE


@pytest.mark.feature("refuted-close-needs-judge")
def test_a_sent_judge_is_refused_whoever_sends_it() -> None:
    for by in (HOLDER, SLAVE, MASTER, "swarm"):
        doc = ledger(comment(SLAVE))
        applied, reason = update(doc, by, proof={"judged_by": SLAVE})
        assert (applied, doc["tasks"][0].get("proof")) == (False, None)
        assert "the write names judged_by" in reason
    assert "the write names judged_by" in refusal(ledger(comment(SLAVE)), **REFUTED, judged_by=SLAVE)


@pytest.mark.feature("refuted-close-needs-judge")
@pytest.mark.parametrize("beside", [{"fix": LINK}, {"filed": "t9"}])
def test_refuted_beside_a_fix_or_a_follow_up_is_refused(beside: dict[str, str]) -> None:
    reason = refusal(ledger(comment(SLAVE)), root_cause="r", **REFUTED, **beside)
    assert "refuted beside fix or filed" in reason


@pytest.mark.feature("refuted-close-needs-judge")
def test_only_a_troubleshoot_task_closes_as_refuted() -> None:
    reason = refusal(ledger(comment(SLAVE), kind="code"))
    assert "kind code, not troubleshoot" in reason
    doc = closed()
    applied, reason = update(doc, SLAVE, kind="ops")
    assert (applied, doc["tasks"][0]["kind"]) == (False, "troubleshoot")
    assert "kind ops, not troubleshoot" in reason


@pytest.mark.feature("refuted-close-needs-judge")
def test_the_holder_before_or_after_the_write_is_no_judge() -> None:
    for before, after in ((SLAVE, ""), ("", SLAVE)):
        doc = ledger(comment(SLAVE), claimed_by=before)
        applied, reason = update(doc, SLAVE, state="done", claimed_by=after, proof=REFUTED)
        assert (applied, doc["tasks"][0]["state"]) == (False, "claimed")
        assert reason.startswith("tasks/t1 cannot close as refuted: ")
    assert closed(comment(MASTER), claimed_by=SLAVE)["tasks"][0]["proof"]["judged_by"] == MASTER


@pytest.mark.feature("refuted-close-needs-judge")
def test_an_amended_judgement_counts_unless_a_master_holds_the_task() -> None:
    amended = comment(SLAVE, edited_at=2)
    assert closed(amended)["tasks"][0]["proof"]["judged_by"] == SLAVE
    assert "cannot close as refuted" in refusal(ledger(amended, claimed_by=MASTER))
    assert closed(comment(SLAVE), claimed_by=MASTER)["tasks"][0]["proof"]["judged_by"] == SLAVE


@pytest.mark.feature("refuted-close-needs-judge")
def test_an_edited_refusal_still_holds_against_a_master() -> None:
    thread = (comment(SLAVE), comment("operator", STANDS, edited_at=2))
    assert "operator said Cause stands:" in refusal(ledger(*thread, claimed_by=MASTER))


@pytest.mark.feature("refuted-close-needs-judge")
def test_a_relay_of_the_holder_is_the_holders_own_word() -> None:
    assert "cannot close as refuted" in refusal(ledger(comment("operator", relayed_by=MASTER), claimed_by=MASTER))
    assert closed(comment("operator", relayed_by=MASTER))["tasks"][0]["proof"]["judged_by"] == "operator"


@pytest.mark.feature("refuted-close-needs-judge")
def test_a_refuted_fix_closes_with_no_fresh_receipt(monkeypatch: pytest.MonkeyPatch) -> None:
    def unread(slug: str, task: dict[str, Any]) -> str:
        return "asked for a receipt"

    monkeypatch.setattr(ledger_tasks, "fresh_refusal", unread)
    fix = {"change": "fix", "repairs": "x", "fresh_check": "fresh-receipt-rule"}
    assert closed(**fix)["tasks"][0]["state"] == "done"
    filed = refusal(ledger(comment(SLAVE), **fix), root_cause="r", evidence=LINK, filed="t9")
    assert filed == "asked for a receipt"


@pytest.mark.feature("refuted-close-needs-judge")
def test_a_later_write_runs_the_same_rule_and_keeps_the_judge() -> None:
    doc = closed()
    assert update(doc, description="b") == (True, "")
    assert update(doc, proof={**REFUTED, "refuted": "nothing was lost"}) == (True, "")
    task = doc["tasks"][0]
    assert (task["description"], task["proof"]["refuted"], task["proof"]["judged_by"]) == (
        "b",
        "nothing was lost",
        SLAVE,
    )
    task["comments"].append({"id": "c9", **comment(MASTER, STANDS)})
    applied, reason = update(doc, description="c")
    assert (applied, task["description"], task["proof"]["judged_by"]) == (False, "b", SLAVE)
    assert "said Cause stands:" in reason


@pytest.mark.feature("refuted-close-needs-judge")
def test_a_reopen_clears_the_refutation_and_keeps_the_evidence() -> None:
    doc = closed()
    assert update(doc, MASTER, state="open", claimed_by="") == (True, "")
    assert (doc["tasks"][0]["state"], doc["tasks"][0]["proof"]) == ("open", {"evidence": LINK})
    again = closed()
    assert update(again, MASTER, state="open", proof={**REFUTED, "output": "o"}) == (True, "")
    assert again["tasks"][0]["proof"] == {"evidence": LINK, "output": "o"}


@pytest.mark.feature("refuted-close-needs-judge")
def test_a_stored_refuted_close_keeps_the_same_shape() -> None:
    ledger_tasks.check_task(closed()["tasks"][0])
    stored: dict[str, Any] = {"id": "t1", "lane": "eng", "kind": "troubleshoot", "state": "done"}
    ledger_tasks.check_task({**stored, "proof": {"root_cause": "r", "evidence": "e", "filed": "t9"}})
    ledger_tasks.check_task({"id": "t1", "lane": "eng", "kind": "code", "state": "done"})
    with pytest.raises(ValueError, match="refuted beside fix or filed"):
        ledger_tasks.check_task({**stored, "proof": {**REFUTED, "judged_by": SLAVE, "filed": "t9"}})
    with pytest.raises(ValueError, match="refuted with no judge"):
        ledger_tasks.check_task({**stored, "proof": REFUTED})
