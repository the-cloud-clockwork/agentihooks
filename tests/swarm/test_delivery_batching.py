from copy import deepcopy
from types import SimpleNamespace
from typing import Any, cast

import pytest

from scripts.swarm import delivery_batching, grouping, readiness
from scripts.swarm.store import SwarmConfig
from scripts.swarm_ledger import ledger_groups, ledger_tasks
from tests.swarm.test_grouping import GroupLedger, doc, ids, task
from tests.swarm.test_grouping import store as store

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


@pytest.mark.parametrize("state", ["claimed", "parked", "pr"])
@pytest.mark.feature("delivery-claim-time-folding")
def test_candidates_include_related_in_flight_work(state: str) -> None:
    owner = related("owner", state=state, claimed_by="engineer@one", branch="owner")
    waiting = related("waiting")
    assert ids(grouping.candidates(doc(owner, waiting))) == [["owner", "waiting"]]


@pytest.mark.feature("delivery-claim-time-folding")
def test_a_shared_phase_without_a_relation_is_not_a_sibling() -> None:
    first = task("first", territory=(), phase="phase", repository_ids=["github.com/o/r"])
    second = task("second", territory=(), phase="phase", repository_ids=["github.com/o/r"])
    assert list(grouping.candidates(doc(first, second))) == []


@pytest.mark.feature("delivery-claim-time-folding")
def test_equal_territories_in_separate_repositories_are_not_siblings() -> None:
    first = related("first")
    second = related("second")
    second["repository_ids"] = ["github.com/other/r"]
    assert list(grouping.candidates(doc(first, second))) == []


@pytest.mark.feature("delivery-claim-time-folding")
def test_deterministic_grouping_does_not_need_a_classifier(store: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    rows = [related("first"), related("second")]
    ledger = GroupLedger(rows)
    monkeypatch.setattr(grouping, "confirm", lambda *_: None)
    grouping.group_pass(
        "sw",
        SwarmConfig("sw", "/repo", max_eng=0, max_ci=0, autonomy="delegate"),
        store,
        ledger,
        doc(*rows),
    )
    assert ledger.groups == [("first", ["second"])]


@pytest.mark.feature("delivery-claim-time-folding")
def test_claim_admission_holds_an_unfolded_sibling_delivery() -> None:
    rows = {row["id"]: row for row in [related("first"), related("second")]}
    snapshot = {"tasks": list(rows.values()), "phases": [], "freezes": []}
    assert not readiness.ready(rows["second"], rows, snapshot, {}, "")


@pytest.mark.feature("delivery-claim-time-folding")
def test_claim_admission_keeps_a_checked_grouped_delivery() -> None:
    rows = {
        row["id"]: row
        for row in [
            related("first", group_members=["second"]),
            related("second", merged_into="first"),
        ]
    }
    snapshot = {"tasks": list(rows.values()), "phases": [], "freezes": []}
    assert readiness.ready(rows["first"], rows, snapshot, {}, "")
    assert not readiness.ready(rows["second"], rows, snapshot, {}, "")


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


@pytest.mark.feature("delivery-claim-time-folding")
def test_shared_policy_preserves_legacy_claims_and_holds_known_siblings() -> None:
    from scripts.swarm import delivery_batching

    alone = task("alone", territory=())
    assert delivery_batching.claim_view([alone]) == {"alone"}
    siblings = [related("first"), related("second")]
    assert delivery_batching.claim_view(siblings) == set()
    siblings[0]["group_members"] = ["second"]
    siblings[1]["merged_into"] = "first"
    assert delivery_batching.claim_view(siblings) == {"first"}


@pytest.mark.feature("delivery-claim-time-folding")
def test_intended_file_count_is_a_union() -> None:
    from scripts.swarm import delivery_batching

    first = related("first")
    second = related("second")
    first["intended_files"] = ["scripts/one.py", "./scripts/two.py"]
    second["intended_files"] = ["scripts/two.py"]
    assert delivery_batching.intended([first, second]) == {
        "scripts/one.py",
        "scripts/two.py",
    }


@pytest.mark.feature("delivery-claim-time-folding")
def test_a_missing_intended_file_estimate_preserves_the_claim() -> None:
    from scripts.swarm import delivery_batching

    first = related("first")
    first.pop("intended_files")
    assert delivery_batching.claim_view([first]) == {"first"}


@pytest.mark.feature("delivery-claim-time-folding")
def test_an_open_task_waits_behind_a_claimed_related_task() -> None:
    from scripts.swarm import dispatcher
    from scripts.swarm_ledger import new_ledger

    owner = related("owner", state="claimed", claimed_by="engineer@one", branch="owner")
    waiting = related(
        "waiting",
        phase="phase",
        description=(
            "Build the queue operation for related delivery work in the swarm package. "
            "The queue.operate seam returns the next related task for its single owner. "
            "Keep every existing queue caller working and leave unrelated tasks untouched. "
            "Done when tests prove the related task waits until one owner holds the delivery."
        ),
    )
    rows = {row["id"]: row for row in [owner, waiting]}
    snapshot = {"tasks": list(rows.values()), "phases": [], "freezes": []}
    assert not readiness.ready(waiting, rows, snapshot, {}, "")
    assert "waiting" not in dispatcher._claimable(rows, snapshot, {}, "", set(), (lambda _: True, lambda _: True), "sw")
    document = new_ledger.build_doc({"title": "Proof", "overview": "o", "sources": [], "phases": []})
    document["tasks"] = [owner, waiting]
    before = deepcopy(document)
    op = {
        "op": "task_update",
        "id": "held-claim",
        "by": "swarm",
        "item": "tasks/waiting",
        "fields": {"state": "claimed", "claimed_by": "engineer@two"},
        "if_state": "open",
        "if_match": {"claimed_by": ""},
    }
    context = cast(
        Any,
        SimpleNamespace(
            at=1,
            rev=1,
            events=[],
            refused=[],
            dropped=[],
            unstored=set(),
            meta={},
            slug="sw",
            dirty=False,
            stamps={},
            record=lambda *args, **kwargs: None,
            author=lambda name: name,
            stamp=lambda *args: None,
        ),
    )
    assert not ledger_tasks.apply(document, op, context)
    assert document == before
    assert "related sibling delivery must fold under one owner before claim" in context.refused


@pytest.mark.feature("delivery-claim-time-folding")
@pytest.mark.parametrize("has_sibling", [False, True])
def test_atomic_claim_rechecks_known_siblings(has_sibling: bool) -> None:
    from scripts.swarm_ledger import new_ledger

    first = task(
        "first",
        territory=["scripts/swarm"],
        phase="phase",
        description=(
            "Build atomic claim admission at the ledger mutation boundary for code work. "
            "The ledger_tasks.apply seam refuses an unfurled sibling and accepts an isolated task. "
            "Preserve the complete document on refusal and keep normal ownership assignment on acceptance. "
            "Done when tests prove both cases through the public mutation command without side effects."
        ),
    )
    rows = [first]
    if has_sibling:
        rows.append(
            task(
                "late",
                territory=["scripts/swarm/queue.py"],
                phase="phase",
                state="pr",
                claimed_by="engineer@two",
            )
        )
    document = new_ledger.build_doc({"title": "Proof", "overview": "o", "sources": [], "phases": []})
    document["tasks"] = rows
    before = deepcopy(document)
    op = {
        "op": "task_update",
        "id": "fresh-claim",
        "by": "swarm",
        "item": "tasks/first",
        "fields": {"state": "claimed", "claimed_by": "engineer@one"},
        "if_state": "open",
        "if_match": {"claimed_by": ""},
    }
    context = cast(
        Any,
        SimpleNamespace(
            at=1,
            rev=1,
            events=[],
            refused=[],
            dropped=[],
            unstored=set(),
            meta={},
            slug="sw",
            dirty=False,
            stamps={},
            record=lambda *args, **kwargs: None,
            author=lambda name: name,
            stamp=lambda *args: None,
        ),
    )
    accepted = ledger_tasks.apply(document, op, context)
    if has_sibling:
        assert not accepted
        assert document == before
        assert any("sibling" in reason for reason in context.refused)
    else:
        assert accepted
        assert first["state"] == "claimed"
        assert first["claimed_by"] == "engineer@one"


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


@pytest.mark.feature("delivery-claim-time-folding")
def test_large_component_folds_in_bounded_writes_without_an_intermediate_claim(
    store: Any,
) -> None:
    rows = [related(f"t{n}") for n in range(7)]
    document = doc(*rows)
    ledger = GroupLedger(rows)
    config = store.config("sw")
    assert grouping.group_pass("sw", config, store, ledger, document) == ["grouped tasks t1, t2, t3, t4 under t0"]
    assert delivery_batching.claim_view(rows) == set()
    assert grouping.group_pass("sw", config, store, ledger, document) == ["grouped tasks t5, t6 under t0"]
    assert delivery_batching.claim_view(rows) == {"t0"}
    assert rows[0]["group_members"] == [f"t{n}" for n in range(1, 7)]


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


@pytest.mark.feature("delivery-claim-time-folding")
def test_readiness_snapshot_shares_one_batching_view_and_refreshes_next_snapshot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.swarm import delivery_batching, readiness

    rows = {row["id"]: row for row in [related("first"), related("second"), task("alone", territory=())]}
    doc = {"tasks": list(rows.values())}
    original = delivery_batching.claim_view
    calls: list[int] = []

    def counted(items: list[dict[str, Any]]) -> set[str]:
        calls.append(len(items))
        return original(items)

    monkeypatch.setattr(delivery_batching, "claim_view", counted)
    monkeypatch.setattr(readiness.claim_hold, "holds", lambda *args: False)
    view = readiness.Snapshot("", rows, doc, {}, "", lambda _: False, lambda _: True)
    for _ in range(2):
        assert readiness.claimable(rows["alone"], "eng", view)
        assert not readiness.claimable(rows["first"], "eng", view)
        assert not readiness.claimable(rows["second"], "eng", view)
    assert calls == [3]
    rows["first"]["group_members"] = ["second"]
    rows["second"]["merged_into"] = "first"
    fresh = readiness.Snapshot("", rows, doc, {}, "", lambda _: False, lambda _: True)
    assert readiness.claimable(rows["first"], "eng", fresh)
    assert not readiness.claimable(rows["second"], "eng", fresh)
    assert not readiness.claimable(rows["first"], "eng", view)
    reused = readiness.Snapshot("", fresh.rows, doc, {}, "", lambda _: False, lambda _: True)
    assert readiness.claimable(rows["first"], "eng", reused)
    assert calls == [3, 3]


@pytest.mark.feature("delivery-claim-time-folding")
def test_readiness_snapshot_preserves_dynamic_generation_reads() -> None:
    from types import SimpleNamespace
    from typing import cast

    from scripts.swarm import readiness
    from tests.chaos.hive import OfferedRows

    generations: dict[str, Any] = {}
    rows = OfferedRows(
        {"alone": task("alone", territory=())},
        lambda: cast(Any, SimpleNamespace(get=generations.get)),
    )
    view = readiness.Snapshot(
        "",
        rows,
        {"tasks": list(rows.values())},
        {},
        "",
        lambda _: False,
        lambda _: True,
    )
    generations["alone"] = SimpleNamespace(value=2)
    recorded = view.rows.get("alone")
    assert recorded is not None
    assert readiness.generation(recorded) == 2
    assert [readiness.generation(row) for row in view.rows.values()] == [2]
    generations["alone"] = SimpleNamespace(value=3)
    recorded = view.rows.get("alone")
    assert recorded is not None
    assert readiness.generation(recorded) == 3


@pytest.mark.feature("delivery-claim-time-folding")
def test_done_work_neither_holds_a_sibling_nor_blocks_its_own_reclaim() -> None:
    done = related("done", state="done", claimed_by="engineer@one", branch="done")
    waiting = related("waiting")
    rows = {row["id"]: row for row in (done, waiting)}
    assert not delivery_batching.held(waiting, rows)
    assert not delivery_batching.held({**done, "state": "claimed"}, {"done": done})
    assert delivery_batching.held({**done, "state": "claimed"}, rows)


@pytest.mark.feature("delivery-claim-time-folding")
def test_a_regroup_fences_every_task_already_in_the_delivery(store: Any) -> None:
    rows = [related(f"t{n}") for n in range(7)]
    document = doc(*rows)
    ledger = GroupLedger(rows)
    config = store.config("sw")
    grouping.group_pass("sw", config, store, ledger, document)
    first = {row["id"]: delivery_batching.fence(row) for row in rows}
    grouping.group_pass("sw", config, store, ledger, document)
    assert [lead for lead, _ in ledger.groups] == ["t0", "t0"]
    assert ledger.guards[0] == {}
    assert ledger.guards[1] == {"if_match": first}
    assert first["t0"]["group_members"] == ["t1", "t2", "t3", "t4"]


@pytest.mark.feature("delivery-claim-time-folding")
def test_an_in_flight_fold_is_proposed_to_the_master_and_every_current_owner(store: Any) -> None:
    from scripts.inbox.store import InboxStore

    owner = related("owner", state="claimed", claimed_by="engineer@one", branch="owner")
    other = related("other", state="pr", claimed_by="engineer@two", branch="other")
    waiting = related("waiting")
    ledger = GroupLedger([owner, other, waiting])
    actions = grouping.group_pass("sw", store.config("sw"), store, ledger, doc(owner, other, waiting))
    assert ledger.groups == []
    assert len(ledger.priorities) == 1
    assert len(actions) == 1 and actions[0].startswith("proposed grouping tasks")
    inbox = InboxStore(store.redis)
    for address in ("engineer@one", "engineer@two"):
        [item] = inbox.inbox(address)
        assert "task group" in item.text
        assert all(name in item.text for name in ("owner", "other", "waiting"))


@pytest.mark.feature("delivery-claim-time-folding")
def test_a_released_pull_request_owner_is_mailed_by_its_branch(store: Any) -> None:
    from scripts.inbox.store import InboxStore

    owner = related("owner", state="pr", claimed_by="", branch="engineer-323133-25893-2")
    waiting = related("waiting")
    ledger = GroupLedger([owner, waiting])
    actions = grouping.group_pass("sw", store.config("sw"), store, ledger, doc(owner, waiting))
    assert len(actions) == 1 and actions[0].startswith("proposed grouping tasks")
    [item] = InboxStore(store.redis).inbox("engineer@323133-25893")
    assert all(name in item.text for name in ("owner", "waiting"))


@pytest.mark.feature("delivery-claim-time-folding")
@pytest.mark.parametrize("branch", [None, "", "feature-fix"])
def test_an_unclaimed_row_without_an_agent_branch_has_no_owner(branch: str | None) -> None:
    assert grouping._owner({"claimed_by": "", "branch": branch}) == ""


@pytest.mark.feature("delivery-claim-time-folding")
def test_a_member_waiting_on_an_unfinished_dependency_is_no_competing_owner() -> None:
    head = related("head", state="pr", claimed_by="engineer@one", branch="head")
    base = related("base", state="done")
    stacked = related("stacked", state="claimed", claimed_by="engineer@two", depends_on=["head"])
    waiting = related("waiting", depends_on=["base", "stacked"])
    rows = {row["id"]: row for row in (head, base, stacked, waiting)}
    assert delivery_batching.claim_view(list(rows.values())) == {"head"}
    assert delivery_batching.held(waiting, rows)
    rows["ready"] = related("ready", depends_on=["base"])
    assert delivery_batching.claim_view(list(rows.values())) == set()
    assert delivery_batching.claim_view([related("lone", depends_on=["elsewhere"])]) == {"lone"}


@pytest.mark.feature("delivery-claim-time-folding")
def test_a_waiting_member_adds_no_intended_files_to_the_claim_view() -> None:
    waiting = related("waiting", depends_on=["first"])
    waiting["intended_files"] = [f"scripts/waiting{n}.py" for n in range(delivery_batching.MAX_FILES)]
    grouped = [
        related("first", group_members=["second"], depends_on=None),
        related("second", merged_into="first"),
        waiting,
    ]
    assert delivery_batching.claim_view(grouped) == {"first"}
    head = related("head", state="pr", claimed_by="engineer@one", branch="head")
    head["intended_files"] = [f"scripts/head{n}.py" for n in range(delivery_batching.MAX_FILES + 1)]
    assert delivery_batching.claim_view([head, related("stacked", depends_on=["head"])]) == {"head"}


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


@pytest.mark.feature("delivery-claim-time-folding")
def test_an_unestimated_repeat_fold_counts_every_task_already_in_the_delivery() -> None:
    def fold(held: int, estimated: bool) -> tuple[bool, dict[str, Any], dict[str, Any], list[str]]:
        members = [related(f"m{n}", merged_into="lead") for n in range(held)]
        lead = related("lead", group_members=[row["id"] for row in members])
        document = doc(lead, *members, related("member"))
        for row in document["tasks"] if not estimated else ():
            row.pop("intended_files")
        before = deepcopy(document)
        fences = {row["id"]: delivery_batching.fence(row) for row in document["tasks"]}
        op = {"op": "task_group", "id": "fold", "by": "swarm", "item": "tasks/lead", "members": ["member"]}
        context = cast(Any, SimpleNamespace(refused=[], stamp=lambda *_: None, record=lambda *args, **kwargs: None))
        applied = ledger_groups.apply(document, {**op, "if_match": fences}, context)
        return applied, document, before, context.refused

    applied, document, before, refused = fold(ledger_groups.MAX_TASKS - 1, estimated=False)
    assert not applied and document == before
    assert refused == [
        f"tasks/lead cannot lead this group: a group without intended files holds at most {ledger_groups.MAX_TASKS} tasks"
    ]
    for held, estimated in ((ledger_groups.MAX_TASKS - 2, False), (ledger_groups.MAX_TASKS - 1, True)):
        applied, document, _, refused = fold(held, estimated)
        assert applied and refused == []
        assert document["tasks"][0]["group_members"] == [*(f"m{n}" for n in range(held)), "member"]


@pytest.mark.feature("delivery-claim-time-folding")
def test_a_lone_task_past_twenty_intended_files_stays_claimable() -> None:
    alone = related("alone")
    alone["intended_files"] = [f"scripts/alone{n}.py" for n in range(delivery_batching.MAX_FILES + 1)]
    assert delivery_batching.claim_view([alone]) == {"alone"}
    assert not delivery_batching.held(alone, {"alone": alone})


@pytest.mark.feature("delivery-claim-time-folding")
def test_the_stage_claim_reads_one_claim_view_for_every_task(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm import stages

    rows = [related("first"), related("second")]
    views: list[int] = []
    view = delivery_batching.claim_view

    def counted(tasks: Any) -> set[str]:
        views.append(len(tasks))
        return view(tasks)

    monkeypatch.setattr(delivery_batching, "claim_view", counted)
    claim = stages.Claim({**doc(*rows), "phases": []}, "")
    assert [claim(row) for row in rows] == [False, False]
    assert views == [2]


@pytest.mark.feature("delivery-claim-time-folding")
@pytest.mark.parametrize("kind", [None, ""])
def test_a_task_with_no_stored_kind_is_held_as_code(kind: str | None) -> None:
    first, second = related("first", kind=kind), related("second")
    assert delivery_batching.held(first, {"first": first, "second": second})


def _grouped(lead_files: int, member_files: int | None) -> list[dict[str, Any]]:
    lead = related("lead", group_members=["member"])
    lead["intended_files"] = [f"scripts/lead{n}.py" for n in range(lead_files)]
    member = related("member", merged_into="lead")
    if member_files is None:
        member.pop("intended_files")
    else:
        member["intended_files"] = [f"scripts/member{n}.py" for n in range(member_files)]
    return [lead, member]


@pytest.mark.feature("delivery-claim-time-folding")
def test_a_grouped_delivery_is_admitted_at_twenty_intended_files_and_held_past_them() -> None:
    at_cap = _grouped(10, delivery_batching.MAX_FILES - 10)
    assert delivery_batching.claim_view(at_cap) == {"lead"}
    past_cap = _grouped(10, delivery_batching.MAX_FILES - 9)
    assert delivery_batching.claim_view(past_cap) == set()
    assert delivery_batching.held(past_cap[0], {row["id"]: row for row in past_cap})


@pytest.mark.feature("delivery-claim-time-folding")
def test_a_grouped_delivery_without_an_estimate_stays_admitted() -> None:
    rows = _grouped(3, None)
    assert delivery_batching.claim_view(rows) == {"lead"}
    assert not delivery_batching.held(rows[0], {row["id"]: row for row in rows})


@pytest.mark.feature("delivery-claim-time-folding")
def test_a_broken_merge_link_admits_no_owner() -> None:
    parent = related("parent", state="done", group_members=["other"])
    orphan = related("orphan", merged_into="parent")
    assert delivery_batching.claim_view([parent, orphan]) == set()
    assert delivery_batching.held(orphan, {"parent": parent, "orphan": orphan})


@pytest.mark.feature("delivery-claim-time-folding")
@pytest.mark.parametrize(("kind", "expected"), [("code", True), ("ci", True), ("ops", False), ("research", False)])
def test_only_code_and_ci_work_is_held_behind_an_unfolded_sibling(kind: str, expected: bool) -> None:
    first = related("first", kind=kind)
    rows = {"first": first, "second": related("second")}
    assert delivery_batching.held(first, rows) is expected


@pytest.mark.feature("delivery-claim-time-folding")
def test_rewriting_an_existing_claim_skips_the_sibling_recheck() -> None:
    from scripts.swarm_ledger import new_ledger

    first = task("first", territory=["scripts/swarm"], phase="phase", state="claimed", claimed_by="engineer@one")
    late = task("late", territory=["scripts/swarm/queue.py"], phase="phase", state="pr", claimed_by="engineer@two")
    assert delivery_batching.held({**first, "state": "open"}, {"first": first, "late": late})
    document = new_ledger.build_doc({"title": "Proof", "overview": "o", "sources": [], "phases": []})
    document["tasks"] = [first, late]
    op = {
        "op": "task_update",
        "id": "repeat-claim",
        "by": "swarm",
        "item": "tasks/first",
        "fields": {"state": "claimed", "claimed_by": "engineer@one"},
    }
    context = cast(
        Any,
        SimpleNamespace(
            at=1,
            rev=1,
            events=[],
            refused=[],
            dropped=[],
            unstored=set(),
            meta={},
            slug="sw",
            dirty=False,
            stamps={},
            record=lambda *args, **kwargs: None,
            author=lambda name: name,
            stamp=lambda *args: None,
        ),
    )
    ledger_tasks.apply(document, op, context)
    assert "related sibling delivery must fold under one owner before claim" not in context.refused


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


def _fold(document: dict[str, Any], members: list[str], **guards: Any) -> tuple[bool, list[str]]:
    context = cast(Any, SimpleNamespace(refused=[], stamp=lambda *_: None, record=lambda *args, **kwargs: None))
    op = {"op": "task_group", "id": "fold", "by": "swarm", "item": "tasks/lead", "members": members, **guards}
    return ledger_groups.apply(document, op, context), context.refused


def _fences(*rows: dict[str, Any]) -> dict[str, Any]:
    return {"if_match": {row["id"]: delivery_batching.fence(row) for row in rows}}


@pytest.mark.feature("delivery-claim-folding")
def test_owner_follows_only_checked_merged_into_links() -> None:
    rows: dict[str, dict[str, Any]] = {
        "lead": {"group_members": ["mid"]},
        "mid": {"merged_into": "lead", "group_members": ["leaf"]},
        "leaf": {"merged_into": "mid"},
        "stray": {"merged_into": "lead"},
        "loop_a": {"merged_into": "loop_b", "group_members": ["loop_b"]},
        "loop_b": {"merged_into": "loop_a", "group_members": ["loop_a"]},
        "bare": {},
        "orphan": {"merged_into": "bare"},
        "lost": {"merged_into": "gone"},
    }
    assert delivery_batching.owner("orphan", rows) == ""
    assert delivery_batching.owner("lost", rows) == ""
    assert delivery_batching.owner("lead", rows) == "lead"
    assert delivery_batching.owner("leaf", rows) == "lead"
    assert delivery_batching.owner("stray", rows) == ""
    assert delivery_batching.owner("ghost", rows) == ""
    assert delivery_batching.owner("loop_a", rows) == ""


@pytest.mark.feature("delivery-claim-folding")
def test_fence_reads_missing_owner_fields_as_an_open_unclaimed_task() -> None:
    fenced = delivery_batching.fence({"id": "bare"})
    assert set(fenced) == set(delivery_batching.FENCE)
    assert {key: fenced.pop(key) for key in ("state", "claimed_by", "claim_generation", "branch")} == {
        "state": "open",
        "claimed_by": "",
        "claim_generation": 0,
        "branch": "",
    }
    assert set(fenced.values()) == {None}


@pytest.mark.feature("delivery-claim-folding")
@pytest.mark.parametrize(
    "fields",
    [{"state": "parked"}, {"claimed_by": "engineer@two"}, {"branch": "member"}, {"group_members": ["child"]}],
)
def test_any_owned_or_in_flight_row_needs_a_fence(fields: dict[str, Any]) -> None:
    rows = [related("lead"), related("member", **fields)]
    if "group_members" in fields:
        rows.append(related("child", merged_into="member"))
    document = doc(*rows)
    before = deepcopy(document)
    assert _fold(document, ["member"]) == (
        False,
        ["tasks/lead cannot lead this group: task group ownership or scope changed; refresh the transfer fences"],
    )
    assert document == before


@pytest.mark.feature("delivery-claim-folding")
@pytest.mark.parametrize(
    ("fields", "transfer"),
    [
        ({"claimed_by": "engineer@two"}, None),
        ({"branch": "member"}, None),
        ({"claimed_by": "engineer@two", "branch": "member"}, {"owner": "engineer@two", "branch": "member"}),
        ({"claimed_by": "engineer@two", "branch": "member"}, {"owner": "engineer@two", "branch": "x", "proof": "run"}),
    ],
)
def test_an_owned_sibling_without_a_complete_acknowledgment_is_refused(
    fields: dict[str, Any], transfer: dict[str, Any] | None
) -> None:
    rows = [related("lead"), related("member", **fields)]
    document = doc(*rows)
    before = deepcopy(document)
    guards = _fences(*rows) | ({} if transfer is None else {"transfers": {"member": transfer}})
    assert _fold(document, ["member"], **guards) == (
        False,
        [
            "tasks/lead cannot lead this group: in flight sibling needs its current owner acknowledgment, branch and proof"
        ],
    )
    assert document == before


@pytest.mark.feature("delivery-claim-folding")
def test_a_regroup_skips_members_the_lead_already_owns_and_checks_the_rest() -> None:
    lead = related("lead", group_members=["old"])
    old = related("old", merged_into="lead", group_members=["odd"], claimed_by="engineer@one", branch="old")
    odd = related("odd", merged_into="lead", claimed_by="engineer@two", branch="odd")
    new = related("new")
    rows = [lead, old, odd, new]
    document = doc(*rows)
    before = deepcopy(document)
    refused = _fold(document, ["new"], **_fences(*rows))
    assert refused == (
        False,
        [
            "tasks/lead cannot lead this group: in flight sibling needs its current owner acknowledgment, branch and proof"
        ],
    )
    assert document == before
    accepted = doc(*deepcopy([lead, old, new]))
    accepted["tasks"][1]["group_members"] = []
    assert _fold(accepted, ["new"], **_fences(*accepted["tasks"])) == (True, [])


@pytest.mark.feature("delivery-claim-folding")
def test_a_regroup_keeps_earlier_transfers_beside_new_ones() -> None:
    earlier = {"owner": "engineer@one", "branch": "old", "proof": "run one"}
    lead = related("lead", group_members=["old"], group_transfers={"old": earlier})
    old = related("old", merged_into="lead")
    new = related("new", claimed_by="engineer@two", branch="new")
    later = {"owner": "engineer@two", "branch": "new", "proof": "run two"}
    document = doc(lead, old, new)
    assert _fold(document, ["new"], transfers={"new": later}, **_fences(lead, old, new)) == (True, [])
    assert lead["group_transfers"] == {"old": earlier, "new": later}


@pytest.mark.feature("delivery-claim-folding")
def test_a_member_whose_link_names_the_lead_without_membership_is_repaired() -> None:
    lead, member = related("lead"), related("member", merged_into="lead")
    document = doc(lead, member)
    assert _fold(document, ["member"], **_fences(lead, member)) == (True, [])
    assert lead["group_members"] == ["member"]


@pytest.mark.feature("delivery-claim-folding")
def test_an_empty_link_counts_as_no_delivery() -> None:
    lead, member = related("lead"), related("member", merged_into="")
    assert _fold(doc(lead, member), ["member"]) == (True, [])
    assert member["merged_into"] == "lead"


@pytest.mark.feature("delivery-claim-folding")
def test_a_stale_fence_on_open_work_is_refused_without_a_write() -> None:
    lead, member = related("lead"), related("member")
    guards = _fences(lead, member)
    member["description"] = "rewritten scope"
    document = doc(lead, member)
    before = deepcopy(document)
    assert _fold(document, ["member"], **guards) == (
        False,
        ["tasks/lead cannot lead this group: task group ownership or scope changed; refresh the transfer fences"],
    )
    assert document == before


@pytest.mark.feature("delivery-claim-folding")
def test_intended_files_are_unknown_when_any_row_has_no_estimate() -> None:
    assert delivery_batching.intended([related("first"), {"id": "bare"}]) is None
