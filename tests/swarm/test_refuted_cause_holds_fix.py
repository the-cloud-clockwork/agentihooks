"""A task that would land a change is not claimable while a task it depends on is done as refuted."""

from types import SimpleNamespace
from typing import Any

import pytest

from scripts.doctor import loop
from scripts.swarm import admission_view, claim_hold, dispatcher
from scripts.swarm.store import SwarmConfig
from scripts.swarm_ledger import ledger_tasks, task_dependencies
from tests.swarm.test_four_holds import answers

pytestmark = pytest.mark.unit

Row = dict[str, Any]
LINK = "https://github.com/o/r/issues/7"
SLAVE, ENGINEER = "slave@a1b2c3-0001", "engineer@a1b2c3-0002"
REFUTED = {"refuted": "the queue lost nothing", "evidence": LINK, "judged_by": SLAVE}
PROVEN = {"root_cause": "the queue drops a message", "evidence": LINK, "filed": "t9"}
WAYS_OUT = "a master drops the dependency, cancels the task or reopens the cause"
FINDING = {
    "id": "f1",
    "kind": "stale claim",
    "subject": "watch-eng-1",
    "summary": "claimed task with no change for 40 minutes",
    "evidence": ["task t1"],
    "threshold": "30 minutes",
    "measure": 40,
}


def doctor_pair(proof: Row, fix: str = "code") -> dict[str, Any]:
    """A ledger with the Doctor's cause closed on this proof and its fix still open."""
    cause, fixed = loop.fix_tasks("watch", FINDING, {"value": "established"}, fix, ())
    tasks = [
        {**row, "id": row["task"], "state": state, "phase": "p1"} for row, state in ((cause, "done"), (fixed, "open"))
    ]
    tasks[0]["proof"] = proof
    return {"overview": "o", "tasks": tasks, "phases": [{"id": "p1", "title": "build"}], "freezes": []}


def fix_answers(doc: dict[str, Any]) -> tuple[str, bool, bool]:
    return answers(doc, doc["tasks"][1]["id"])


def reason(*names: str) -> str:
    return f"it waits on task{'s' if len(names) > 1 else ''} {', '.join(names)}, closed as refuted: {WAYS_OUT}"


def rows(proof: Row = REFUTED, **fields: Any) -> dict[str, Row]:
    work = {"id": "work", "state": "open", "lane": "eng", "depends_on": ["cause"], **fields}
    return {"cause": {"id": "cause", "kind": "troubleshoot", "state": "done", "proof": proof}, "work": work}


@pytest.mark.parametrize("fix", ["code", "tune"])
@pytest.mark.feature("refuted-cause-holds-fix")
def test_the_doctors_fix_waits_on_its_refuted_cause_and_the_reason_names_it(fix: str) -> None:
    doc = doctor_pair(REFUTED, fix)
    assert fix_answers(doc) == (reason(doc["tasks"][0]["id"]), True, False)


@pytest.mark.parametrize("fix", ["code", "tune"])
@pytest.mark.feature("refuted-cause-holds-fix")
def test_the_doctors_fix_is_claimable_once_its_cause_is_proven(fix: str) -> None:
    assert fix_answers(doctor_pair(PROVEN, fix)) == ("", False, True)


@pytest.mark.parametrize("kind", ["code", "ci", "ops", "tune", None])
@pytest.mark.feature("refuted-cause-holds-fix")
def test_a_task_that_lands_a_change_waits(kind: str | None) -> None:
    found = rows(REFUTED, **({"kind": kind} if kind else {}))
    assert task_dependencies.ready(found["work"], found) is False
    assert claim_hold.waits(found["work"], found) == reason("cause")


@pytest.mark.parametrize("kind", ["plan", "research", "review", "troubleshoot"])
@pytest.mark.feature("refuted-cause-holds-fix")
def test_a_task_that_may_need_the_refutation_starts(kind: str) -> None:
    found = rows(kind=kind)
    assert task_dependencies.ready(found["work"], found) is True
    assert claim_hold.waits(found["work"], found) == ""


@pytest.mark.feature("refuted-cause-holds-fix")
def test_dropping_the_dependency_frees_the_task() -> None:
    doc = doctor_pair(REFUTED)
    doc["tasks"][1]["depends_on"] = []
    assert fix_answers(doc) == ("", False, True)


@pytest.mark.feature("refuted-cause-holds-fix")
def test_dropping_the_dependency_frees_a_task_parked_on_the_cause() -> None:
    found = rows(parked_on=["cause"], depends_on=[])
    assert claim_hold.waits(found["work"], found) == ""


@pytest.mark.feature("refuted-cause-holds-fix")
def test_a_reopened_cause_is_an_open_dependency_again() -> None:
    found = rows()
    found["cause"] |= {"state": "open", "proof": {"evidence": LINK}}
    assert claim_hold.waits(found["work"], found) == "it waits on task cause"


@pytest.mark.feature("refuted-cause-holds-fix")
def test_a_refutation_the_ledger_did_not_close_is_an_open_dependency() -> None:
    found = rows()
    found["cause"]["state"] = "blocked"
    assert claim_hold.waits(found["work"], found) == "it waits on task cause"


@pytest.mark.feature("refuted-cause-holds-fix")
def test_the_reason_names_every_refuted_cause_before_the_open_dependencies() -> None:
    found = rows(depends_on=["open", "cause", "second"])
    found |= {"open": {"id": "open", "state": "open"}, "second": {**found["cause"], "id": "second"}}
    assert claim_hold.waits(found["work"], found) == reason("cause", "second")


@pytest.mark.parametrize(("proof", "state"), [(REFUTED, "open"), (PROVEN, "claimed")])
@pytest.mark.feature("refuted-cause-holds-fix")
def test_the_ledger_takes_the_claim_only_on_a_proven_cause(proof: Row, state: str) -> None:
    doc = doctor_pair(proof)
    claim(doc)
    assert doc["tasks"][1]["state"] == state


@pytest.mark.feature("refuted-cause-holds-fix")
def test_a_claimed_fix_keeps_its_agent_when_its_cause_is_refuted() -> None:
    doc = doctor_pair(REFUTED)
    doc["tasks"][1] |= {"state": "claimed", "claimed_by": ENGINEER}
    claim(doc, state="pr")
    assert (doc["tasks"][1]["state"], doc["tasks"][1]["claimed_by"]) == ("pr", ENGINEER)


def claim(doc: dict[str, Any], state: str = "claimed") -> None:
    ctx: Any = SimpleNamespace(
        meta={}, refused=[], dirty=False, record=lambda *_, **__: None, stamp=lambda *_: None, slug="sw"
    )
    fields = {"state": state, "claimed_by": ENGINEER}
    item = f"tasks/{doc['tasks'][1]['id']}"
    ledger_tasks._update(doc, {"op": "task_update", "id": "u1", "by": "swarm", "item": item, "fields": fields}, ctx)
    assert ctx.refused == []


@pytest.mark.parametrize(("proof", "kept"), [(REFUTED, {"refuted": REFUTED["refuted"]}), (PROVEN, None)])
@pytest.mark.feature("refuted-cause-holds-fix")
def test_the_ranking_worker_gets_the_refuted_mark_and_no_other_proof(proof: Row, kept: Row | None) -> None:
    doc = doctor_pair(proof)
    config = SwarmConfig("sw", "/repo", 1, 0)
    sent = dispatcher.rank_payload(dispatcher.Gathered("sw", config, doc, 1, None, None, {}, frozenset())).doc
    assert sent["tasks"][0].get("proof") == kept
    assert fix_answers({**doc, "tasks": sent["tasks"]}) == fix_answers(doc)


@pytest.mark.feature("refuted-cause-holds-fix")
def test_the_hub_reads_the_proof_of_the_tasks_a_task_names() -> None:
    assert "proof" in admission_view.RELATED_FIELDS
