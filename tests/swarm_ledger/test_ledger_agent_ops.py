import json
import sys
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts" / "swarm_ledger"))

from scripts.swarm_ledger import ledger_agent_ops, ledger_core  # noqa: E402
from scripts.swarm_ledger.api import schemas  # noqa: E402


@pytest.mark.feature("swarm-review-close")
@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        ({"state": "open", "claimed_by": ""}, True),
        ({}, True),
        ({"claimed_by": ""}, True),
        ({"state": "open"}, True),
        ({"state": "claimed", "claimed_by": "reviewer"}, False),
        ({"state": "open", "claimed_by": "reviewer"}, False),
        ({"state": "done", "claimed_by": ""}, False),
    ],
)
def test_scope_write_checks_open_and_unclaimed_at_write_time(fields: dict[str, Any], expected: bool) -> None:
    task = {"id": "review", "comments": [], **fields}
    operation = {
        "op": "set",
        "id": "close-review",
        "by": "swarm",
        "path": "tasks/review/out_of_scope",
        "value": True,
        "if_state": ["open"],
        "if_match": {"claimed_by": ""},
        "status": "The pull request has merged or closed.",
    }
    assert schemas.check_operations(
        {"operation_id": "scope-review", "ops": [operation], "guards": {}}, ledger_core, ("review",)
    ) == [operation]
    ledger_agent_ops.check(operation)
    ctx = ledger_core.Context(meta(), 1)
    assert ledger_agent_ops.apply({"tasks": [task]}, operation, ctx) is expected
    assert task.get("out_of_scope", False) is expected


@pytest.mark.feature("swarm-review-close")
@pytest.mark.parametrize("guard", [{"if_state": "open"}, {"if_match": {"description": "changed"}}])
def test_scope_write_rejects_invalid_task_guards(guard: dict[str, Any]) -> None:
    operation = {
        "op": "set",
        "id": "close-review",
        "by": "swarm",
        "path": "tasks/review/out_of_scope",
        "value": True,
        **guard,
    }
    with pytest.raises(ValueError):
        ledger_agent_ops.check(operation)


@pytest.mark.feature("swarm-review-close")
def test_scope_write_guards_require_a_task_path() -> None:
    operation = {
        "op": "set",
        "id": "close-review",
        "by": "swarm",
        "path": "phases/phase/out_of_scope",
        "value": True,
        "if_state": ["open"],
    }
    with pytest.raises(ValueError, match=r"^set guards require a task path$"):
        ledger_agent_ops.check(operation)


def meta():
    member = {"joined_at": 1, "last_seen": 1, "claims": [], "handled_rev": 0}
    members = {"boss": {**member, "role": "orchestrator"}, "eng": {**member, "role": "member"}}
    return {"rev": 0, "stamps": {}, "events": [], "members": members}


def step(state, kind, **fields):
    ctx = ledger_core.Context(state, state["rev"] * 10)
    if kind == "sync":
        ctx.record("operator", "stats sync requested", "", id=fields["id"])
        done = True
    else:
        done = ledger_agent_ops.apply({}, {"op": "ack", "id": "a", "by": kind, "rev": fields["rev"]}, ctx)
    state["events"] += ctx.events
    state["rev"] = ctx.rev
    return done, ctx


def answers(state):
    return [(e["by"], e["kind"], e["target"], e["id"], e["at"]) for e in state["events"] if e["by"] != "operator"]


def test_the_orchestrators_ack_of_the_check_records_one_answer_at_the_ack_time():
    state = meta()
    step(state, "sync", id="s1")
    done, ctx = step(state, "boss", rev=1)
    assert (done, ctx.dirty, state["members"]["boss"]["handled_rev"]) == (True, True, 1)
    assert answers(state) == [("boss", "stats check answered", "", "s1", 10)]
    step(state, "boss", rev=2)
    assert answers(state) == [("boss", "stats check answered", "", "s1", 10)]


def test_a_members_ack_and_an_ack_before_the_check_record_nothing():
    state = meta()
    step(state, "boss", rev=0)
    step(state, "sync", id="s1")
    step(state, "eng", rev=2)
    step(state, "boss", rev=1)
    assert answers(state) == []
    assert state["members"]["boss"]["handled_rev"] == 1


def test_each_new_check_gets_its_own_answer_and_only_the_latest_is_answered():
    state = meta()
    step(state, "sync", id="s1")
    step(state, "boss", rev=1)
    step(state, "sync", id="s2")
    step(state, "sync", id="s3")
    step(state, "boss", rev=4)
    assert [a[3] for a in answers(state)] == ["s1", "s3"]


def test_an_ack_from_someone_who_never_joined_changes_nothing():
    state = meta()
    step(state, "sync", id="s1")
    done, ctx = step(state, "ghost", rev=1)
    assert (done, ctx.dirty, answers(state)) == (False, False, [])


def test_join_then_leave_keeps_launch_evidence_after_events_expire():
    from scripts.swarm import launch_check
    from scripts.swarm.store import AgentRecord

    state = meta()
    agent = AgentRecord("worker", "eng", "t1", launched_at=100)
    for action, at in [("join", 120), ("join", 130), ("leave", 140)]:
        ctx = ledger_core.Context(state, at)
        assert ledger_agent_ops.apply({}, {"op": action, "by": agent.name}, ctx)
    state["events"] = []
    state = json.loads(json.dumps(state))
    assert agent.name not in state["members"]
    assert launch_check.joined_at(agent, {"_meta": state}) == 120


def test_rejoining_retains_each_membership_start_once():
    from scripts.swarm import launch_check
    from scripts.swarm.store import AgentRecord

    state = meta()
    for action, at in [("join", 120), ("join", 130), ("leave", 140), ("join", 170), ("leave", 180)]:
        ctx = ledger_core.Context(state, at)
        assert ledger_agent_ops.apply({}, {"op": action, "by": "worker"}, ctx)
    assert state["join_history"] == {"worker": [120, 170]}
    first = AgentRecord("worker", "eng", "t1", launched_at=100)
    second = AgentRecord("worker", "eng", "t2", launched_at=150)
    assert launch_check.joined_at(first, {"_meta": state}) == 120
    assert launch_check.joined_at(second, {"_meta": state}) == 170


def test_a_leave_from_outside_the_crew_names_its_reason():
    state = meta()
    ctx = ledger_core.Context(state, 10)
    assert ledger_agent_ops.apply({}, {"op": "leave", "by": "stranger"}, ctx) is False
    assert ctx.refused == ["leave refused: stranger has not joined this ledger"]
    assert ctx.events == []
    ctx = ledger_core.Context(state, 20)
    assert ledger_agent_ops.apply({}, {"op": "leave", "by": "eng"}, ctx) is True
    assert ctx.refused == []
    assert "eng" not in state["members"]


def test_adding_an_item_whose_id_exists_changes_nothing_and_reports_success() -> None:
    state = meta()
    doc: dict[str, object] = {}
    first = {"op": "add_item", "list": "followups", "id": "f1", "text": "First text", "by": "eng"}
    assert ledger_agent_ops.apply(doc, first, ledger_core.Context(state, 10)) is True
    again = ledger_core.Context(state, 20)
    assert ledger_agent_ops.apply(doc, {**first, "text": "Second text"}, again) is True
    assert doc["followups"] == [{"id": "f1", "text": "First text", "comments": [], "done": False}]
    assert again.events == []


def test_an_expert_follow_up_is_refused_by_name_and_adds_nothing() -> None:
    doc: dict[str, object] = {}
    ctx = ledger_core.Context(meta(), 10)
    op = {"op": "add_item", "list": "followups", "id": "f1", "text": "Check the disk", "by": "expert@abcdef-0001"}
    assert ledger_agent_ops.apply(doc, op, ctx) is False
    assert ctx.refused == [
        "expert@abcdef-0001 files no follow up: an expert works one mission to its end: do the work inside the "
        "mission or ask the master with agentihooks msg send"
    ]
    assert doc == {} and ctx.events == []


def test_an_expert_question_is_added_like_any_other() -> None:
    doc: dict[str, object] = {}
    ctx = ledger_core.Context(meta(), 10)
    op = {"op": "add_item", "list": "questions", "id": "q1", "text": "Which batch", "by": "expert@abcdef-0001"}
    assert ledger_agent_ops.apply(doc, op, ctx) is True
    assert ctx.refused == []
    assert doc["questions"] == [{"id": "q1", "text": "Which batch", "comments": [], "answers": []}]
