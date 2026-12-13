from copy import deepcopy
from types import SimpleNamespace
from typing import Any, cast

import pytest

from scripts.swarm import delivery_batching
from scripts.swarm_ledger import ledger_groups, ledger_tasks
from tests.swarm.test_grouping import doc, task

pytestmark = pytest.mark.feature("delivery-claim-folding")


def related(task_id: str, **fields: Any) -> dict[str, Any]:
    return task(
        task_id,
        territory=("scripts/swarm",),
        repository_ids=["github.com/o/r"],
        seams=["queue.operate"],
        doc_items=["priorities:batching"],
        intended_files=[f"scripts/{task_id}.py"],
        **fields,
    )


@pytest.mark.feature("delivery-claim-folding")
def test_task_contract_accepts_structured_batching_evidence() -> None:
    ledger_tasks.check(
        {
            "op": "task_update",
            "id": "metadata",
            "by": "swarm",
            "item": "tasks/first",
            "fields": {
                "repository_ids": ["github.com/o/r"],
                "seams": ["queue.operate"],
                "intended_files": ["scripts/a.py"],
            },
        }
    )


@pytest.mark.feature("delivery-claim-folding")
def test_in_flight_fold_requires_and_preserves_a_fenced_transfer() -> None:
    owner = related("owner", state="claimed", claimed_by="engineer@one", branch="owner")
    waiting = related("waiting")
    op = {
        "op": "task_group",
        "id": "fold",
        "by": "swarm",
        "item": "tasks/owner",
        "members": ["waiting"],
        "if_match": {
            "owner": delivery_batching.fence(owner),
            "waiting": delivery_batching.fence(waiting),
        },
    }
    ledger_groups.check(op)


@pytest.mark.feature("delivery-claim-folding")
def test_fenced_fold_applies_without_losing_scope_and_replays_idempotently() -> None:
    owner = related(
        "owner",
        state="claimed",
        claimed_by="engineer@one",
        claim_generation=1,
        branch="owner",
        proof={"command": "existing proof"},
    )
    waiting = related("waiting", description="member scope", proof={"command": "member proof"})
    before = deepcopy([owner, waiting])
    document = doc(owner, waiting)
    op = {
        "op": "task_group",
        "id": "fold",
        "by": "swarm",
        "item": "tasks/owner",
        "members": ["waiting"],
        "if_match": {
            "owner": delivery_batching.fence(owner),
            "waiting": delivery_batching.fence(waiting),
        },
    }
    context = cast(
        Any,
        SimpleNamespace(refused=[], stamp=lambda *_: None, record=lambda *args, **kwargs: None),
    )
    assert ledger_groups.apply(document, op, context)
    assert owner["group_members"] == ["waiting"]
    assert waiting["merged_into"] == "owner"
    for saved, original in zip([owner, waiting], before):
        for field in ("description", "proof", "claimed_by", "branch"):
            assert saved.get(field) == original.get(field)
    applied = deepcopy(document)
    assert ledger_groups.apply(document, op, context)
    assert document == applied
    assert context.refused == []


@pytest.mark.feature("delivery-claim-folding")
def test_stale_transfer_refuses_without_changing_any_scope() -> None:
    owner = related(
        "owner",
        state="claimed",
        claimed_by="engineer@replacement",
        claim_generation=2,
        branch="replacement",
    )
    waiting = related("waiting")
    document = doc(owner, waiting)
    before = deepcopy(document)
    op = {
        "op": "task_group",
        "id": "fold",
        "by": "swarm",
        "item": "tasks/owner",
        "members": ["waiting"],
        "if_match": {
            "owner": delivery_batching.fence(
                {
                    **owner,
                    "claimed_by": "engineer@one",
                    "claim_generation": 1,
                    "branch": "owner",
                }
            ),
            "waiting": delivery_batching.fence(waiting),
        },
    }
    context = cast(
        Any,
        SimpleNamespace(refused=[], stamp=lambda *_: None, record=lambda *args, **kwargs: None),
    )
    assert not ledger_groups.apply(document, op, context)
    assert document == before
    assert context.refused


@pytest.mark.feature("delivery-claim-folding")
@pytest.mark.parametrize("ack", ["missing", "wrong", "accepted"])
@pytest.mark.parametrize("nested", [False, True])
def test_active_member_requires_current_transfer_acknowledgment(ack: str, nested: bool) -> None:
    lead = related("lead")
    active = related(
        "active",
        state="claimed",
        claimed_by="engineer@two",
        branch="member",
        claim_generation=2,
        proof={"command": "existing proof"},
    )
    member = related("member", group_members=["active"]) if nested else active
    rows = [lead, member]
    if nested:
        active["merged_into"] = "member"
        rows.append(active)
    document = doc(*rows)
    before = deepcopy(document)
    op = {
        "op": "task_group",
        "id": "fold",
        "by": "swarm",
        "item": "tasks/lead",
        "members": [member["id"]],
        "if_match": {row["id"]: delivery_batching.fence(row) for row in rows},
        "transfers": {}
        if ack == "missing"
        else {
            "active": {
                "owner": "engineer@two" if ack == "accepted" else "engineer@old",
                "branch": "member",
                "proof": "https://example.com/transfer",
            },
        },
    }
    context = cast(
        Any,
        SimpleNamespace(refused=[], stamp=lambda *_: None, record=lambda *args, **kwargs: None),
    )
    ledger_groups.check(op)
    result = ledger_groups.apply(document, op, context)
    if ack == "accepted":
        assert result
        assert lead["group_transfers"] == op["transfers"]
        assert member["merged_into"] == "lead"
        if nested:
            assert active["merged_into"] == "member"
        for saved, original in zip(rows, before["tasks"]):
            for field in (
                "description",
                "proof",
                "claimed_by",
                "branch",
                "claim_generation",
            ):
                assert saved.get(field) == original.get(field)
        applied = deepcopy(document)
        assert ledger_groups.apply(document, op, context)
        assert document == applied
        assert context.refused == []
    else:
        assert not result
        assert document == before
        assert any("acknowledgment" in reason for reason in context.refused)


@pytest.mark.feature("delivery-claim-folding")
def test_changed_descendant_scope_refuses_a_stale_transfer() -> None:
    from scripts.swarm import delivery_batching

    lead = related("lead")
    member = related("member")
    descendant = related("descendant", state="claimed", claimed_by="engineer@three", branch="descendant")
    document = doc(lead, member, descendant)
    op = {
        "op": "task_group",
        "id": "fold",
        "by": "swarm",
        "item": "tasks/lead",
        "members": ["member"],
        "if_match": {row["id"]: delivery_batching.fence(row) for row in (lead, member)},
    }
    member["group_members"] = ["descendant"]
    descendant["merged_into"] = "member"
    before = deepcopy(document)
    context = cast(
        Any,
        SimpleNamespace(refused=[], stamp=lambda *_: None, record=lambda *args, **kwargs: None),
    )
    assert not ledger_groups.apply(document, op, context)
    assert document == before
    assert context.refused


@pytest.mark.feature("delivery-claim-folding")
@pytest.mark.parametrize(
    "field, value",
    [
        ("state", "pr"),
        ("claimed_by", "engineer@replacement"),
        ("claim_generation", 2),
        ("branch", "replacement"),
        ("group_members", ["waiting"]),
        ("merged_into", "waiting"),
        ("territory", ["hooks"]),
        ("repository_ids", ["github.com/o/other"]),
        ("repositories", ["/workspace/other"]),
        ("doc_items", ["priorities:other"]),
        ("doc_item", "priorities:other"),
        ("seams", ["other.boundary"]),
        ("phase", "other-phase"),
        ("plan_url", "https://github.com/o/r/issues/2"),
        ("plan_slice", "other-slice"),
        ("slice", "https://github.com/o/r/issues/2#other"),
        ("intended_files", ["scripts/other.py"]),
        ("description", "changed delivery scope"),
        ("contract", {"condition": "changed", "method": "CI", "judge": "checks"}),
    ],
)
def test_each_owner_or_scope_change_invalidates_a_captured_fence(field: str, value: Any) -> None:
    owner = related(
        "owner",
        state="claimed",
        claimed_by="engineer@one",
        claim_generation=1,
        branch="owner",
    )
    waiting = related("waiting")
    document = doc(owner, waiting)
    op = {
        "op": "task_group",
        "id": "fold",
        "by": "swarm",
        "item": "tasks/owner",
        "members": ["waiting"],
        "if_match": {row["id"]: delivery_batching.fence(row) for row in (owner, waiting)},
    }
    if isinstance(value, list) and isinstance(owner.get(field), list):
        owner[field][:] = value
    else:
        owner[field] = value
    before = deepcopy(document)
    context = cast(
        Any,
        SimpleNamespace(refused=[], stamp=lambda *_: None, record=lambda *args, **kwargs: None),
    )
    assert not ledger_groups.apply(document, op, context)
    assert document == before
    assert context.refused


def _refused_fold(*rows: dict[str, Any], members: tuple[str, ...] = ("member",)) -> list[str]:
    document = doc(*rows)
    before = deepcopy(document)
    op = {"op": "task_group", "id": "fold", "by": "swarm", "item": "tasks/lead", "members": list(members)}
    context = cast(Any, SimpleNamespace(refused=[], stamp=lambda *_: None, record=lambda *args, **kwargs: None))
    assert not ledger_groups.apply(document, op, context)
    assert document == before
    return context.refused


@pytest.mark.feature("delivery-claim-folding")
def test_a_member_of_another_delivery_cannot_lead_a_fold() -> None:
    owner = related("owner", group_members=["lead"])
    lead = related("lead", merged_into="owner")
    [reason] = _refused_fold(owner, lead, related("member"))
    assert reason.endswith("a grouped sibling cannot replace its delivery owner")


@pytest.mark.feature("delivery-claim-folding")
def test_closed_work_cannot_fold_into_a_delivery() -> None:
    [reason] = _refused_fold(related("lead"), related("member", state="done"))
    assert reason.endswith("only active in scope siblings can fold")


@pytest.mark.feature("delivery-claim-folding")
def test_a_sibling_owned_by_another_delivery_is_refused_until_refreshed() -> None:
    other = related("other", group_members=["member"])
    [reason] = _refused_fold(related("lead"), related("member", merged_into="other"), other)
    assert reason.endswith("a sibling belongs to another delivery; refresh its owner")


@pytest.mark.feature("delivery-claim-folding")
def test_a_fold_whose_scope_names_a_missing_task_is_refused() -> None:
    assert _refused_fold(related("lead", group_members=["ghost"]), related("member")) == [
        "group scope contains a missing member"
    ]


@pytest.mark.feature("delivery-claim-folding")
def test_a_fold_over_twenty_intended_files_is_refused() -> None:
    lead, member = related("lead"), related("member")
    lead["intended_files"] = [f"scripts/lead{n}.py" for n in range(11)]
    member["intended_files"] = [f"scripts/member{n}.py" for n in range(10)]
    [reason] = _refused_fold(lead, member)
    assert reason.endswith("task group exceeds twenty intended files; record a coherent partition")
    member["intended_files"].pop()
    document = doc(lead, member)
    op = {"op": "task_group", "id": "fold", "by": "swarm", "item": "tasks/lead", "members": ["member"]}
    context = cast(Any, SimpleNamespace(refused=[], stamp=lambda *_: None, record=lambda *args, **kwargs: None))
    assert ledger_groups.apply(document, op, context)


@pytest.mark.feature("delivery-claim-folding")
def test_a_retry_with_new_transfers_over_a_grouped_set_is_refused_without_a_write() -> None:
    owner = related("owner")
    waiting = related("waiting")
    document = doc(owner, waiting)
    op = {"op": "task_group", "id": "fold", "by": "swarm", "item": "tasks/owner", "members": ["waiting"]}
    context = cast(Any, SimpleNamespace(refused=[], stamp=lambda *_: None, record=lambda *args, **kwargs: None))
    assert ledger_groups.apply(document, op, context)
    applied = deepcopy(document)
    stale = {**op, "transfers": {"waiting": {"owner": "engineer@two", "branch": "late", "proof": "run"}}}
    assert not ledger_groups.apply(document, stale, context)
    assert document == applied
    assert context.refused == [
        "tasks/owner cannot lead this group: task group ownership or scope changed; refresh the transfer fences"
    ]
