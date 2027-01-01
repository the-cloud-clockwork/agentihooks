from typing import Any

import pytest

from scripts.swarm import fresh_proof
from scripts.swarm_ledger import ledger_kinds, ledger_tasks, task_dependencies
from scripts.swarm_ledger.ledger_core import Context
from tests.swarm_ledger.test_stacked_branch_readiness import Branches, branches

published_remote = branches


def claim(doc: dict, state: str = "claimed", by: str = "swarm") -> tuple[dict, Context]:
    doc["tasks"][0].setdefault("description", "word " * 40 + "\nProof: the stored outcome passes.")
    op = {
        "op": "task_update",
        "id": "claim",
        "by": by,
        "item": "tasks/work",
        "fields": {"state": state, "claimed_by": "engineer-next"},
        "if_state": ["open"],
    }
    ledger_tasks.check(op)
    ctx = Context({"rev": 0, "stamps": {}}, 1)
    assert ledger_tasks.apply(doc, op, ctx)
    assert ctx.refused == []
    return doc["tasks"][0], ctx


@pytest.mark.parametrize("field", ["depends_on", "parked_on"])
@pytest.mark.parametrize("target", ["claimed", "pr"])
@pytest.mark.parametrize(
    ("state", "branch", "eligible"),
    [
        ("open", "", False),
        ("open", "feature", False),
        ("blocked", "feature", False),
        ("claimed", "", False),
        ("pr", "", False),
        ("claimed", "feature", True),
        ("pr", "feature", True),
        ("done", "", True),
    ],
)
def test_claim_checks_dependencies_added_after_selection(
    field: str, target: str, state: str, branch: str, eligible: bool, published_remote: Branches
) -> None:
    work = {
        "id": "work",
        "title": "repair",
        "repositories": [published_remote.repository],
        "description": "word " * 40 + "\nProof: the stored outcome passes.",
        "lane": "eng",
        "state": "open",
        "claimed_by": "",
    }
    doc = {"tasks": [work, {"id": "dep", "state": state, "branch": branch}]}
    selected = dict(work)
    work[field] = ["dep"]

    live, ctx = claim(doc, target)

    accepted = eligible and (field == "depends_on" or state == "done")
    assert "depends_on" not in selected and "parked_on" not in selected
    assert (live["state"], live["claimed_by"]) == ((target, "engineer-next") if accepted else ("open", ""))
    assert ctx.dirty == accepted


def test_claim_without_dependencies_still_applies():
    work = {
        "id": "work",
        "title": "repair",
        "description": "word " * 40 + "\nProof: the stored outcome passes.",
        "lane": "eng",
        "state": "open",
        "claimed_by": "",
    }
    live, ctx = claim({"tasks": [work]})
    assert (live["state"], live["claimed_by"], ctx.dirty) == ("claimed", "engineer-next", True)


@pytest.mark.parametrize("kind", ["code", "ci", None])
@pytest.mark.parametrize(("state", "eligible"), [("claimed", False), ("pr", False), ("done", True)])
def test_a_tune_task_waits_for_its_code_dependency_to_be_done(kind, state, eligible):
    work = {"id": "work", "title": "measure", "lane": "ci", "kind": "tune", "state": "open", "claimed_by": ""}
    dep = {"id": "dep", "state": state, "branch": "feature", **({"kind": kind} if kind else {})}
    work["depends_on"] = ["dep"]

    live, ctx = claim({"tasks": [work, dep]})

    assert (live["state"], live["claimed_by"]) == (("claimed", "engineer-next") if eligible else ("open", ""))
    assert ctx.dirty == eligible


@pytest.mark.parametrize(
    ("work_kind", "dep_kind"), [("tune", "tune"), ("tune", "research"), ("tune", "ops"), ("code", "code")]
)
def test_other_kind_pairs_still_stack_on_a_claimed_dependency_branch(
    work_kind: str, dep_kind: str, published_remote: Branches
) -> None:
    work = {
        "id": "work",
        "title": "x",
        "lane": "eng",
        "kind": work_kind,
        "state": "open",
        "claimed_by": "",
        "repositories": [published_remote.repository],
    }
    dep = {"id": "dep", "state": "claimed", "branch": "feature", "kind": dep_kind}
    work["depends_on"] = ["dep"]

    live, ctx = claim({"tasks": [work, dep]})

    assert (live["state"], live["claimed_by"], ctx.dirty) == ("claimed", "engineer-next", True)


@pytest.mark.parametrize("state", ["claimed", "pr"])
def test_retained_pull_claim_waits_for_all_dependencies_to_finish(state):
    work = {
        "id": "work",
        "title": "repair",
        "description": "word " * 40 + "\nProof: the stored outcome passes.",
        "lane": "eng",
        "state": "open",
        "claimed_by": "",
        "pr_url": "https://github.com/o/r/pull/3",
        "depends_on": ["dep"],
    }
    dep = {"id": "dep", "state": state, "branch": "feature"}
    doc = {"tasks": [work, dep]}

    live, ctx = claim(doc, "pr")

    assert (live["state"], live["claimed_by"], ctx.dirty) == ("open", "", False)
    assert live["pr_url"] == "https://github.com/o/r/pull/3"
    dep["state"] = "done"
    live, ctx = claim(doc, "pr")
    assert (live["state"], live["claimed_by"], ctx.dirty) == ("pr", "engineer-next", True)


@pytest.mark.parametrize("field", ["depends_on", "parked_on"])
def test_claim_waits_when_a_current_dependency_is_missing(field):
    work = {
        "id": "work",
        "title": "repair",
        "description": "word " * 40 + "\nProof: the stored outcome passes.",
        "lane": "eng",
        "state": "open",
        "claimed_by": "",
        field: ["done", "missing"],
    }
    live, ctx = claim({"tasks": [work, {"id": "done", "state": "done"}]})
    assert (live["state"], live["claimed_by"], ctx.dirty) == ("open", "", False)


def test_claim_treats_an_unspecified_state_as_open():
    work = {
        "id": "work",
        "title": "repair",
        "description": "word " * 40 + "\nProof: the stored outcome passes.",
        "lane": "eng",
        "claimed_by": "",
        "depends_on": ["dep"],
    }
    live, ctx = claim({"tasks": [work, {"id": "dep", "state": "open"}]})
    assert "state" not in live
    assert (live["claimed_by"], ctx.dirty) == ("", False)


def test_a_tune_task_is_not_ready_while_its_dependency_is_missing_from_the_rows():
    task = {"id": "m", "kind": "tune", "depends_on": ["gone"]}
    assert task_dependencies.ready(task, {"m": task}) is False


@pytest.mark.parametrize(("task", "read_only"), [({}, False), ({"kind": "ci"}, False), ({"kind": "tune"}, True)])
def test_read_only_names_every_kind_that_keeps_no_branch(task, read_only):
    assert ledger_kinds.read_only(task) is read_only


@pytest.mark.parametrize(
    ("state", "by", "fields"),
    [
        ("open", "engineer", {"state": "claimed", "claimed_by": "engineer-next"}),
        ("claimed", "swarm", {"state": "pr", "claimed_by": "engineer-next"}),
        ("open", "swarm", {"state": "open", "claimed_by": "engineer-next"}),
        ("open", "swarm", {"state": "claimed", "claimed_by": ""}),
        ("open", "swarm", {"branch": "retained-branch"}),
        ("pr", "swarm", {"claimed_by": "engineer-next"}),
    ],
)
def test_dependency_guard_preserves_nonclaim_updates(state, by, fields):
    work = {
        "id": "work",
        "title": "repair",
        "description": "word " * 40 + "\nProof: the stored outcome passes.",
        "lane": "eng",
        "state": state,
        "claimed_by": "previous",
        "depends_on": ["dep"],
    }
    doc = {"tasks": [work, {"id": "dep", "state": "open"}]}
    op = {"op": "task_update", "id": "update", "by": by, "item": "tasks/work", "fields": fields}
    ledger_tasks.check(op)
    ctx = Context({"rev": 0, "stamps": {}}, 1)

    assert ledger_tasks.apply(doc, op, ctx)

    assert ctx.refused == []
    assert ctx.dirty
    assert all(work[key] == value for key, value in fields.items())


COMMIT = f"https://github.com/o/r/commit/{'c' * 40}"
PULL = "https://github.com/o/r/pull/3"
LANDED: dict[str, Any] = {"id": "dep", "state": "open", "claimed_by": "", "awaiting": "fresh", "pr_url": COMMIT}
AFTER_MERGE = {"contract": {"after": "yes"}}


def waiting(**fields: Any) -> dict[str, Any]:
    return {
        "id": "work",
        "title": "Dependent work",
        "description": "word " * 40 + "\nProof: the stored outcome passes.",
        "lane": "eng",
        "state": "open",
        "claimed_by": "",
        "depends_on": ["dep"],
        **fields,
    }


def claimed(work: dict[str, Any], dependency: dict[str, Any]) -> bool:
    """Whether the ledger takes a claim on ``work``, after checking that the offer rule answers the same."""
    offered = task_dependencies.ready(work, {"work": work, "dep": dependency})
    live, ctx = claim({"tasks": [work, dependency]})
    assert offered == ctx.dirty == (live["state"] == "claimed")
    return offered


def test_the_ledger_and_the_fresh_proof_name_the_fresh_wait_alike() -> None:
    assert ledger_kinds.FRESH == fresh_proof.FRESH


@pytest.mark.feature("landed-task-frees-waiters")
@pytest.mark.parametrize("named", ["depends_on", "parked_on"])
@pytest.mark.parametrize("kind", ["code", "ci", "research", "troubleshoot"])
@pytest.mark.parametrize(
    "landing",
    [{}, {"pr_url": PULL}, {"state": "pr", "claimed_by": "engineer-last", "pr_url": PULL}],
    ids=["commit", "pull request", "merged outside the pass"],
)
def test_a_landed_piece_that_waits_for_its_fresh_check_frees_its_waiter(
    landing: dict[str, Any], kind: str, named: str
) -> None:
    lists = {"depends_on": [], named: ["dep"]}
    assert claimed(waiting(kind=kind, **lists), {**LANDED, **landing})


@pytest.mark.feature("landed-task-frees-waiters")
def test_a_waiter_with_its_own_pull_request_is_freed_by_a_landed_piece() -> None:
    assert claimed(waiting(pr_url="https://github.com/o/r/pull/9"), dict(LANDED))


@pytest.mark.feature("landed-task-frees-waiters")
@pytest.mark.parametrize(
    "change",
    [
        {"awaiting": "fix"},
        {"awaiting": ""},
        {"awaiting": "verify"},
        {"awaiting": "live"},
        {"pr_url": ""},
        {"state": "blocked"},
        {"proof": {"refuted": "the cause", "evidence": COMMIT}},
    ],
    ids=["red", "reopened", "after merge proof", "live proof", "reopened without a link", "blocked", "refuted"],
)
def test_a_reopened_or_refuted_piece_holds_its_waiter_again(change: dict[str, Any]) -> None:
    assert not claimed(waiting(), {**LANDED, **change})


@pytest.mark.feature("landed-task-frees-waiters")
@pytest.mark.parametrize(
    "proof",
    [{"kind": "tune"}, {"kind": "ops"}, AFTER_MERGE, {"kind": "ci", **AFTER_MERGE}],
    ids=["tune", "ops", "code after merge", "ci after merge"],
)
@pytest.mark.parametrize("state", ["open", "pr"])
def test_a_waiter_that_proves_the_running_services_waits_until_the_piece_is_done(
    state: str, proof: dict[str, Any], published_remote: Branches
) -> None:
    work = waiting(**proof, repositories=[published_remote.repository])
    landed = {**LANDED, "state": state, "branch": "feature", "branch_repo": published_remote.origin}
    assert not claimed(work, landed)
    assert claimed(work, {**landed, "state": "done", "awaiting": ""})


@pytest.mark.feature("landed-task-frees-waiters")
def test_another_unfinished_piece_still_holds_a_waiter_of_a_landed_one() -> None:
    work = waiting(depends_on=["dep", "other"])
    rows = {"work": work, "dep": LANDED, "other": {"id": "other", "state": "open"}}
    assert not task_dependencies.ready(work, rows)
