import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from urllib.parse import parse_qs, urlsplit

import pytest

from hooks import config
from hooks.context import delivery_requirements
from scripts import ci_requeue
from scripts.swarm import (
    delivery_batching,
    delivery_relations,
    grouping,
    ledger_client,
    merge_queue,
    queue_record,
    readiness,
)
from scripts.swarm.store import SwarmConfig, SwarmError
from scripts.swarm_ledger import ledger_groups, ledger_tasks
from tests.swarm.client_class import client_class
from tests.swarm.test_grouping import GroupLedger, doc, ids, task
from tests.swarm.test_grouping import delivery_limits as delivery_limits
from tests.swarm.test_grouping import store as store
from tests.swarm.test_merge_queue_direct import URL, GitHub
from tests.swarm.test_merge_queue_direct import no_sleep as no_sleep
from tests.swarm_ledger.test_delivery_siblings import row as sibling_row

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
    monkeypatch.setattr("hooks.classifier.runner.run", lambda *_, **__: pytest.fail("grouping asked the classifier"))
    grouping.group_pass(
        "sw",
        SwarmConfig("sw", "/repo", max_eng=0, max_ci=0, autonomy="delegate"),
        store,
        ledger,
        doc(*rows),
    )
    assert ledger.groups == [("first", ["second"])]


@pytest.mark.parametrize(("second_files", "groups"), [(9, [["first", "second"]]), (10, [])])
@pytest.mark.feature("delivery-claim-time-folding")
def test_grouping_skips_a_related_component_over_the_file_cap(second_files: int, groups: list[list[str]]) -> None:
    first = related("first")
    second = related("second")
    first["intended_files"] = [f"scripts/first{n}.py" for n in range(11)]
    second["intended_files"] = [f"scripts/second{n}.py" for n in range(second_files)]
    assert ids(grouping.candidates(doc(first, second))) == groups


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
    before = {row["id"]: delivery_batching.fence(row) for row in rows[:5]}
    grouping.group_pass("sw", config, store, ledger, document)
    first = {row["id"]: delivery_batching.fence(row) for row in rows}
    grouping.group_pass("sw", config, store, ledger, document)
    assert [lead for lead, _ in ledger.groups] == ["t0", "t0"]
    assert ledger.guards[0] == {"if_match": before}
    assert ledger.guards[1] == {"if_match": first}
    assert first["t0"]["group_members"] == ["t1", "t2", "t3", "t4"]


@pytest.mark.feature("delivery-claim-folding")
def test_a_first_group_from_the_grouping_pass_replays_as_applied(store: Any) -> None:
    rows = [related("lead"), related("member")]
    stored = deepcopy(doc(*rows))
    answers: list[tuple[bool, list[str]]] = []

    class Folding(GroupLedger):
        def group_tasks(self, slug: Any, lead: Any, members: Any, **guards: Any) -> None:
            super().group_tasks(slug, lead, members, **guards)
            answers.append(_fold(stored, list(members), **guards))
            answers.append(_fold(stored, list(members), **guards))

    ledger = Folding(rows)
    grouping.group_pass("sw", store.config("sw"), store, ledger, doc(*rows))
    assert ledger.groups == [("lead", ["member"])]
    assert answers == [(True, []), (True, [])]
    assert stored["tasks"][0]["group_members"] == ["member"]
    assert stored["tasks"][1]["merged_into"] == "lead"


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
    waiting["intended_files"] = [f"scripts/waiting{n}.py" for n in range(config.CODEREVIEW_FILELIMIT)]
    grouped = [
        related("first", group_members=["second"], depends_on=None),
        related("second", merged_into="first"),
        waiting,
    ]
    assert delivery_batching.claim_view(grouped) == {"first"}
    head = related("head", state="pr", claimed_by="engineer@one", branch="head")
    head["intended_files"] = [f"scripts/head{n}.py" for n in range(config.CODEREVIEW_FILELIMIT + 1)]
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
def test_a_fold_over_one_hundred_intended_files_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "CODEREVIEW_FILELIMIT", 100)
    lead, member = related("lead"), related("member")
    lead["intended_files"] = [f"scripts/lead{n}.py" for n in range(51)]
    member["intended_files"] = [f"scripts/member{n}.py" for n in range(50)]
    [reason] = _refused_fold(lead, member)
    assert reason.endswith(
        "task group exceeds the AGENTIHOOKS_CODEREVIEW_FILELIMIT cap of 100 intended files; send it to the master"
    )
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
    alone["intended_files"] = [f"scripts/alone{n}.py" for n in range(config.CODEREVIEW_FILELIMIT + 1)]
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
    at_cap = _grouped(10, config.CODEREVIEW_FILELIMIT - 10)
    assert delivery_batching.claim_view(at_cap) == {"lead"}
    past_cap = _grouped(10, config.CODEREVIEW_FILELIMIT - 9)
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


@pytest.mark.feature("delivery-claim-folding")
def test_a_transfer_entry_that_is_not_an_object_is_refused_with_no_write() -> None:
    lead = related("lead")
    member = related("member", state="claimed", claimed_by="engineer@two", claim_generation=1, branch="member")
    guards = {**_fences(lead, member), "transfers": {"member": "acknowledged"}}
    op = {"op": "task_group", "id": "fold", "by": "swarm", "item": "tasks/lead", "members": ["member"], **guards}
    with pytest.raises(ValueError, match="task_group transfers must record owner acknowledgments and proof"):
        ledger_groups.check(op)
    document = doc(lead, member)
    before = deepcopy(document)
    assert _fold(document, ["member"], **guards) == (
        False,
        [
            "tasks/lead cannot lead this group: in flight sibling needs its current owner acknowledgment, branch and proof"
        ],
    )
    assert document == before


@pytest.mark.feature("delivery-claim-folding")
def test_an_identical_retry_over_a_changed_member_is_refused_with_no_write() -> None:
    lead, member = related("lead"), related("member")
    guards = _fences(lead, member)
    document = doc(lead, member)
    assert _fold(document, ["member"], **guards) == (True, [])
    member["description"] = "rewritten scope"
    applied = deepcopy(document)
    assert _fold(document, ["member"], **guards) == (
        False,
        ["tasks/lead cannot lead this group: task group ownership or scope changed; refresh the transfer fences"],
    )
    assert document == applied


@pytest.mark.feature("delivery-claim-folding")
def test_an_identical_retry_without_a_fence_over_grouped_work_is_refused() -> None:
    lead, member = related("lead"), related("member")
    document = doc(lead, member)
    assert _fold(document, ["member"]) == (True, [])
    applied = deepcopy(document)
    assert _fold(document, ["member"]) == (
        False,
        ["tasks/lead cannot lead this group: task group ownership or scope changed; refresh the transfer fences"],
    )
    assert document == applied


@pytest.mark.feature("delivery-claim-folding")
def test_a_replayed_repair_of_a_listed_member_answers_applied() -> None:
    lead, member = related("lead", group_members=["member"]), related("member")
    guards = _fences(lead, member)
    document = doc(lead, member)
    assert _fold(document, ["member"], **guards) == (True, [])
    assert lead["group_members"] == ["member"]
    applied = deepcopy(document)
    assert _fold(document, ["member"], **guards) == (True, [])
    assert document == applied


@pytest.mark.feature("delivery-claim-folding")
def test_a_replay_onto_a_lead_with_earlier_members_answers_applied() -> None:
    lead = related("lead", group_members=["old"])
    old, member = related("old", merged_into="lead"), related("member")
    guards = _fences(lead, old, member)
    document = doc(lead, old, member)
    assert _fold(document, ["member"], **guards) == (True, [])
    assert lead["group_members"] == ["old", "member"]
    applied = deepcopy(document)
    assert _fold(document, ["member"], **guards) == (True, [])
    assert document == applied


class BatchLedger:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows

    def tasks_targeting(self, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        return [self.rows[0]]

    def delivery_siblings(self, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        return self.rows

    def members(self, slug: str) -> list[dict[str, Any]]:
        assert slug == "sw"
        return [{"id": "master@sw", "role": "orchestrator"}, {"id": "master@old", "role": "member"}]


class SizedGitHub(GitHub):
    def __init__(self, count: int) -> None:
        super().__init__(queue={"id": "queue"}, rollup=True)
        self.count = count

    def __call__(self, command: list[str], **kwargs: Any) -> Any:
        if command[2] == "graphql" and command[4] == f"query={merge_queue.ENTRIES}":
            return self.answer(
                command, {"data": {"resource": {"repository": {"mergeQueue": {"entries": {"nodes": []}}}}}}
            )
        return super().__call__(command, **kwargs)

    def pull(self) -> dict[str, Any]:
        row = super().pull()
        row["changedFiles"] = self.count
        row["repository"]["nameWithOwner"] = "o/r"
        return row


UNFOLDED = "related sibling deliveries must fold under one checked owner before queueing"


def _batched(monkeypatch: pytest.MonkeyPatch, rows: list[dict[str, Any]]) -> None:
    monkeypatch.setenv("AGENTIHOOKS_SWARM", "sw")
    monkeypatch.setattr(ledger_client, "LedgerClient", client_class(BatchLedger(rows)))


@pytest.mark.parametrize("state", ["open", "claimed", "parked", "pr"])
@pytest.mark.feature("delivery-queue-admission")
def test_nine_file_sibling_delivery_never_mutates_queue(state: str, monkeypatch: pytest.MonkeyPatch) -> None:
    _batched(monkeypatch, [related("first", pr_url=URL), related("second", state=state)])
    github = SizedGitHub(9)
    with pytest.raises(SwarmError, match=f"^{UNFOLDED}$"):
        merge_queue.operate("queue", URL, github)
    assert github.enqueued == []
    assert github.merged == []


@pytest.mark.parametrize("count", [10, 20])
@pytest.mark.feature("delivery-queue-admission")
def test_compliant_file_counts_keep_existing_enqueue(count: int, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AGENTIHOOKS_SWARM", raising=False)
    github = SizedGitHub(count)
    result = merge_queue.operate("queue", URL, github)
    assert result["queued"]
    assert len(github.enqueued) == 1
    assert github.merged == []


@pytest.mark.feature("delivery-queue-admission")
def test_twenty_one_file_delivery_is_refused_before_mutation() -> None:
    github = SizedGitHub(21)
    with pytest.raises(
        SwarmError,
        match="^delivery exceeds the AGENTIHOOKS_CODEREVIEW_FILELIMIT cap of 20 changed files;"
        " send it to the master, whose checked decision for this head admits it$",
    ):
        merge_queue.operate("queue", URL, github)
    assert github.enqueued == []
    assert github.merged == []


@pytest.mark.feature("delivery-queue-admission")
def test_the_file_cap_and_floor_come_from_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "CODEREVIEW_FILELIMIT", 7)
    monkeypatch.setattr(config, "DELIVERY_MIN_FILES", 3)
    monkeypatch.delenv("AGENTIHOOKS_SWARM", raising=False)
    over = SizedGitHub(8)
    with pytest.raises(
        SwarmError,
        match="^delivery exceeds the AGENTIHOOKS_CODEREVIEW_FILELIMIT cap of 7 changed files;"
        " send it to the master, whose checked decision for this head admits it$",
    ):
        merge_queue.operate("queue", URL, over)
    assert over.enqueued == []
    with pytest.raises(SwarmError, match="^small delivery needs checked sibling evidence or an evidenced outage$"):
        merge_queue.operate("queue", URL, SizedGitHub(2))
    for count in (3, 7):
        assert merge_queue.operate("queue", URL, SizedGitHub(count))["queued"]
    lead, member = related("lead"), related("member")
    lead["intended_files"] = [f"scripts/lead{n}.py" for n in range(4)]
    member["intended_files"] = [f"scripts/member{n}.py" for n in range(4)]
    [reason] = _refused_fold(lead, member)
    assert reason.endswith(
        "task group exceeds the AGENTIHOOKS_CODEREVIEW_FILELIMIT cap of 7 intended files; send it to the master"
    )


@pytest.mark.parametrize("count", [1, 9])
@pytest.mark.feature("delivery-queue-admission")
def test_a_small_delivery_without_a_swarm_is_refused(count: int, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AGENTIHOOKS_SWARM", raising=False)
    github = SizedGitHub(count)
    with pytest.raises(SwarmError, match="^small delivery needs checked sibling evidence or an evidenced outage$"):
        merge_queue.operate("queue", URL, github)
    assert github.enqueued == []


@pytest.mark.feature("delivery-queue-admission")
def test_checked_isolated_small_delivery_is_admitted(monkeypatch: pytest.MonkeyPatch) -> None:
    _batched(monkeypatch, [related("first", pr_url=URL)])
    result = merge_queue.operate("queue", URL, SizedGitHub(9))
    assert result["queued"]
    assert result["batching"] == {"head": "abc", "files": 9, "members": ["first"]}


@pytest.mark.feature("delivery-queue-admission")
def test_a_small_delivery_whose_siblings_folded_into_it_is_admitted(monkeypatch: pytest.MonkeyPatch) -> None:
    rows = [
        related("first", pr_url=URL, group_members=["second"]),
        related("second", state="pr", merged_into="first"),
    ]
    _batched(monkeypatch, rows)
    result = merge_queue.operate("queue", URL, SizedGitHub(9))
    assert result["queued"]
    assert result["batching"] == {"head": "abc", "files": 9, "members": ["first", "second"]}


@pytest.mark.feature("delivery-queue-admission")
def test_a_hotfix_title_does_not_waive_siblings(monkeypatch: pytest.MonkeyPatch) -> None:
    _batched(monkeypatch, [related("first", pr_url=URL, title="urgent outage hotfix"), related("second")])
    github = SizedGitHub(9)
    with pytest.raises(SwarmError, match="sibling"):
        merge_queue.operate("queue", URL, github)
    assert not github.enqueued


@pytest.mark.feature("delivery-queue-admission")
def test_delivery_context_and_installed_planner_agree() -> None:
    context = delivery_requirements.render(20, 10)
    planner = Path("profiles/package/roles/planner/CLAUDE.md").read_text()
    for term in ("AGENTIHOOKS_DELIVERY_MIN_FILES", "AGENTIHOOKS_CODEREVIEW_FILELIMIT", "sibling", "outage", "padding"):
        assert term in context
        assert term in planner
    for text in (context, planner):
        assert text.lower().count("split") == text.lower().count("never split")
        assert "divide" not in text.lower()
        assert "twenty" not in text.lower()


@pytest.mark.feature("delivery-queue-admission")
def test_a_small_sibling_delivery_cannot_squash(monkeypatch: pytest.MonkeyPatch) -> None:
    targets: list[tuple[str, str]] = []

    class Targeted(BatchLedger):
        def tasks_targeting(self, slug: str, url: str) -> list[dict[str, Any]]:
            targets.append((slug, url))
            return super().tasks_targeting(slug, url)

    monkeypatch.setenv("AGENTIHOOKS_SWARM", "sw")
    rows = [related("first", pr_url=URL), related("second", state="pr")]
    monkeypatch.setattr(ledger_client, "LedgerClient", client_class(Targeted(rows)))
    github = SizedGitHub(9)
    github.queue = None
    with pytest.raises(SwarmError, match="sibling"):
        merge_queue.operate("queue", URL, github)
    assert targets == [("sw", URL)]
    assert not github.enqueued
    assert not github.merged


OUTAGE = {
    "incident": "https://status.example/incidents/one",
    "evidence": "https://status.example/proofs/one",
    "head": "abc",
    "approved_by": "master@sw",
}


@pytest.mark.feature("delivery-queue-admission")
def test_checked_outage_admission_records_its_evidence(monkeypatch: pytest.MonkeyPatch) -> None:
    _batched(monkeypatch, [related("first", pr_url=URL, batching_outage=OUTAGE), related("second")])
    result = merge_queue.operate("queue", URL, SizedGitHub(9))
    assert result["queued"]
    assert result["batching"]["outage"] == OUTAGE


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("head", "older"),
        ("approved_by", "engineer@sw"),
        ("incident", "http://status.example/incidents/one"),
        ("evidence", "https://user:secret@status.example/proofs/one"),
        ("evidence", 7),
    ],
)
@pytest.mark.feature("delivery-queue-admission")
def test_an_outage_that_fails_any_check_waives_nothing(field: str, value: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    outage = {**OUTAGE, field: value}
    _batched(monkeypatch, [related("first", pr_url=URL, batching_outage=outage), related("second")])
    github = SizedGitHub(9)
    with pytest.raises(SwarmError, match="sibling"):
        merge_queue.operate("queue", URL, github)
    assert not github.enqueued


@pytest.mark.feature("delivery-queue-admission")
def test_an_outage_on_a_sibling_task_waives_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    _batched(monkeypatch, [related("first", pr_url=URL), related("second", batching_outage=OUTAGE)])
    with pytest.raises(SwarmError, match="sibling"):
        merge_queue.operate("queue", URL, SizedGitHub(9))


@pytest.mark.feature("delivery-queue-admission")
def test_an_outage_with_an_extra_field_waives_nothing() -> None:
    masters = {"master@sw"}
    assert delivery_batching.outage({"batching_outage": {**OUTAGE, "note": "x"}}, "abc", masters) == {}
    assert delivery_batching.outage({"batching_outage": "outage"}, "abc", masters) == {}
    assert delivery_batching.outage({"batching_outage": OUTAGE}, "abc", masters) == OUTAGE
    assert delivery_batching.outage({"batching_outage": OUTAGE}, "abc", {"master@new"}) == {}


@pytest.mark.parametrize("approver", ["master@old", "master@gone"])
@pytest.mark.feature("delivery-queue-admission")
def test_an_outage_approved_by_a_master_that_is_not_current_waives_nothing(
    approver: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    outage = {**OUTAGE, "approved_by": approver}
    _batched(monkeypatch, [related("first", pr_url=URL, batching_outage=outage), related("second")])
    github = SizedGitHub(9)
    with pytest.raises(SwarmError, match=f"^{UNFOLDED}$"):
        merge_queue.operate("queue", URL, github)
    assert not github.enqueued


@pytest.mark.feature("delivery-queue-admission")
def test_late_sibling_invalidates_a_solo_admission(monkeypatch: pytest.MonkeyPatch) -> None:
    rows = [related("first", pr_url=URL)]
    _batched(monkeypatch, rows)
    github = SizedGitHub(9)

    def arrive(head: str) -> None:
        assert head == "abc"
        rows.append(related("late", state="claimed", claimed_by="engineer@two"))

    with pytest.raises(SwarmError, match="sibling"):
        merge_queue.operate("queue", URL, github, admit=arrive)
    assert not github.enqueued
    assert not github.merged


@pytest.mark.parametrize("size", [None, 0, "9", True])
@pytest.mark.feature("delivery-queue-admission")
def test_missing_size_is_never_an_isolated_exception(size: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    class Unmeasured(SizedGitHub):
        def pull(self) -> dict[str, Any]:
            row = super().pull()
            if size is None:
                row.pop("changedFiles")
            else:
                row["changedFiles"] = size
            return row

    _batched(monkeypatch, [related("first", pr_url=URL)])
    github = Unmeasured(9)
    with pytest.raises(
        SwarmError, match="^delivery size is unverified; read unique changed files on the observed pull request head$"
    ):
        merge_queue.operate("queue", URL, github)
    assert not github.enqueued
    assert not github.merged


@pytest.mark.feature("delivery-queue-admission")
def test_incomplete_sibling_evidence_holds_small_delivery(monkeypatch: pytest.MonkeyPatch) -> None:
    _batched(monkeypatch, [related("first", pr_url=URL), {"id": "unknown", "batching_unknown": 1}])
    github = SizedGitHub(9)
    with pytest.raises(
        SwarmError, match="^sibling evidence is incomplete; missing identity cannot establish isolation$"
    ):
        merge_queue.operate("queue", URL, github)
    assert not github.enqueued
    assert not github.merged


@pytest.mark.feature("delivery-queue-admission")
def test_a_pull_request_no_task_owns_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    class Unowned(BatchLedger):
        def tasks_targeting(self, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
            return []

    monkeypatch.setenv("AGENTIHOOKS_SWARM", "sw")
    monkeypatch.setattr(ledger_client, "LedgerClient", client_class(Unowned([])))
    with pytest.raises(SwarmError, match="^sibling evidence has no task owning this pull request$"):
        merge_queue.operate("queue", URL, SizedGitHub(12))


@pytest.mark.parametrize(
    "error", [ledger_client.LedgerUnreachable, ledger_client.LedgerRefused, ledger_client.LedgerGone]
)
@pytest.mark.feature("delivery-queue-admission")
def test_an_unreadable_ledger_refuses_the_queue(error: type[SwarmError], monkeypatch: pytest.MonkeyPatch) -> None:
    class Unreadable(BatchLedger):
        def delivery_siblings(self, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
            raise error("ledger down")

    monkeypatch.setenv("AGENTIHOOKS_SWARM", "sw")
    monkeypatch.setattr(ledger_client, "LedgerClient", client_class(Unreadable([related("first", pr_url=URL)])))
    github = SizedGitHub(12)
    with pytest.raises(SwarmError, match="^sibling evidence is unreadable: ledger down$"):
        merge_queue.operate("queue", URL, github)
    assert not github.enqueued


@pytest.mark.feature("delivery-queue-admission")
@pytest.mark.parametrize("has_sibling", [False, True])
def test_queue_admission_uses_explicit_journal_swarm(monkeypatch: pytest.MonkeyPatch, has_sibling: bool) -> None:
    rows = [related("first", pr_url=URL)]
    if has_sibling:
        rows.append(related("second"))
    seen: list[tuple[str, str]] = []

    class ScopedLedger(BatchLedger):
        def tasks_targeting(self, slug: str, url: str) -> list[dict[str, Any]]:
            seen.append((slug, url))
            return super().tasks_targeting(slug, url)

        def delivery_siblings(self, slug: str, task_id: str) -> list[dict[str, Any]]:
            seen.append((slug, task_id))
            return super().delivery_siblings(slug, task_id)

    monkeypatch.setenv("AGENTIHOOKS_SWARM", "wrong")
    monkeypatch.setattr(ledger_client, "LedgerClient", client_class(ScopedLedger(rows)))
    journal = SimpleNamespace(
        context={"swarm": "explicit"}, groups=lambda: [], write=lambda *args, **kwargs: {}, admitted=lambda head: {}
    )
    github = SizedGitHub(9)
    if has_sibling:
        with pytest.raises(SwarmError, match="sibling"):
            merge_queue.operate("queue", URL, github, journal=journal)
        assert not github.enqueued
    else:
        assert merge_queue.operate("queue", URL, github, journal=journal)["queued"]
    assert seen == [("explicit", URL), ("explicit", "first")]


@pytest.mark.feature("delivery-queue-admission")
def test_squash_admission_uses_explicit_journal_swarm(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AGENTIHOOKS_SWARM", raising=False)
    monkeypatch.setattr(ledger_client, "LedgerClient", client_class(BatchLedger([related("first", pr_url=URL)])))
    journal = SimpleNamespace(
        context={"swarm": "explicit"}, groups=lambda: [], write=lambda *args, **kwargs: {}, admitted=lambda head: {}
    )
    github = SizedGitHub(9)
    github.queue = None
    result = merge_queue.operate("queue", URL, github, journal=journal)
    assert result["merge_commit"] == "m1"
    assert result["batching"] == {"head": "abc", "files": 9, "members": ["first"]}
    assert len(github.merged) == 1


@pytest.mark.feature("delivery-queue-admission")
def test_an_outage_on_a_later_owned_task_is_found_past_an_unowned_sibling(monkeypatch: pytest.MonkeyPatch) -> None:
    lead = related("first", pr_url=URL, batching_outage=OUTAGE)

    class LeadLast(BatchLedger):
        def tasks_targeting(self, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
            return [lead]

    monkeypatch.setenv("AGENTIHOOKS_SWARM", "sw")
    monkeypatch.setattr(ledger_client, "LedgerClient", client_class(LeadLast([related("second"), lead])))
    result = merge_queue.operate("queue", URL, SizedGitHub(9))
    assert result["queued"]
    assert result["batching"]["outage"] == OUTAGE


@pytest.mark.feature("delivery-queue-admission")
def test_a_lone_delivery_with_a_broken_merge_link_has_no_checked_owner() -> None:
    rows = [related("first", pr_url=URL, merged_into="ghost")]
    with pytest.raises(SwarmError, match=f"^{UNFOLDED}$"):
        delivery_batching.admission({"headRefOid": "abc", "changedFiles": 9}, rows, {"first"})


@pytest.mark.feature("delivery-queue-admission")
def test_client_uses_one_projected_relation_query(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, str]] = []

    def resource(self: Any, slug: str, path: str) -> list[dict[str, Any]]:
        calls.append((slug, path))
        return [sibling_row("lead")]

    monkeypatch.setattr(ledger_client.LedgerClient, "_resource", resource)
    client = ledger_client.LedgerClient()
    result = client.delivery_siblings("sw", "lead")
    assert result[0]["id"] == "lead"
    assert len(calls) == 1
    assert calls[0][0] == "sw"
    target = urlsplit(calls[0][1])
    assert target.path == "tasks"
    assert parse_qs(target.query) == {"siblings": ["lead"], "fields": [",".join(delivery_relations.FIELDS)]}


@pytest.mark.feature("delivery-queue-admission")
def test_client_reads_the_ledger_members_as_one_collection(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, str, bool]] = []
    members = [{"id": "master@sw", "role": "orchestrator"}]

    def resource(self: Any, slug: str, path: str, collection: bool = False) -> list[dict[str, Any]]:
        calls.append((slug, path, collection))
        return members

    monkeypatch.setattr(ledger_client.LedgerClient, "_resource", resource)
    assert ledger_client.LedgerClient().members("sw") == members
    assert calls == [("sw", "members", True)]


class Recorded(queue_record.Journal):
    def groups(self) -> list[dict[str, Any]]:
        return []


def recorded(home: Path, url: str = URL, context: dict[str, Any] | None = None) -> Recorded:
    return Recorded(url, environ={"AGENTIHOOKS_HOME": str(home)}, context=context)


def journal_lines(home: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in (home / "merge-queue-events.jsonl").read_text().splitlines()]


def admitted_record(head: str = "abc", **fields: Any) -> dict[str, Any]:
    return {
        "action": "queue",
        "pull": URL,
        "expected_head": head,
        "errors": [],
        "batching": {"head": head, "files": 12, "members": ["first"]},
        **fields,
    }


def seed(home: Path, *records: dict[str, Any]) -> None:
    (home / "merge-queue-events.jsonl").write_text("".join(json.dumps(record) + "\n" for record in records))


class Unowned(BatchLedger):
    def tasks_targeting(self, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        return []


@pytest.mark.feature("delivery-queue-admission")
def test_a_master_hotfix_queues_three_files_with_no_owning_task(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_SWARM", "sw")
    monkeypatch.setattr(ledger_client, "LedgerClient", client_class(Unowned([])))

    class Unread(Recorded):
        def admitted(self, head: str) -> dict[str, Any]:
            raise AssertionError("a hotfix never reads earlier admissions")

    github = SizedGitHub(3)
    hotfix = {"swarm": "sw", "exempt": "hotfix"}
    journal = Unread(URL, environ={"AGENTIHOOKS_HOME": str(tmp_path)}, context=hotfix)
    result = merge_queue.operate("queue", URL, github, journal=journal)
    assert result["queued"]
    assert len(github.enqueued) == 1
    [record] = journal_lines(tmp_path)
    assert (record["action"], record["errors"], record["exempt"]) == ("queue", [], "hotfix")
    assert record["batching"] == {"head": "abc", "files": 3, "exempt": "hotfix"}


@pytest.mark.feature("delivery-queue-admission")
def test_without_the_hotfix_exemption_the_same_delivery_is_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_SWARM", "sw")
    monkeypatch.setattr(ledger_client, "LedgerClient", client_class(Unowned([])))
    github = SizedGitHub(3)
    with pytest.raises(SwarmError, match="^sibling evidence has no task owning this pull request$"):
        merge_queue.operate("queue", URL, github, journal=recorded(tmp_path, context={"swarm": "sw"}))
    assert not github.enqueued
    assert not (tmp_path / "merge-queue-events.jsonl").exists()


@pytest.mark.feature("delivery-queue-admission")
def test_a_hotfix_squash_records_its_exemption(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("AGENTIHOOKS_SWARM", raising=False)
    journal = recorded(tmp_path, context={"exempt": "hotfix"})
    github = SizedGitHub(2)
    github.queue = None
    result = merge_queue.operate("queue", URL, github, journal=journal)
    assert result["merge_commit"] == "m1"
    assert journal.context == {"exempt": "hotfix", "batching": {"head": "abc", "files": 2, "exempt": "hotfix"}}


@pytest.mark.parametrize(("head", "outcome"), [("abc", "queued"), ("older", "refused")])
@pytest.mark.feature("delivery-queue-admission")
def test_the_requeue_sweep_keeps_an_admission_only_on_the_same_head(
    head: str, outcome: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("AGENTIHOOKS_SWARM", raising=False)
    seed(tmp_path, admitted_record(head))
    monkeypatch.setattr(ci_requeue, "candidates", lambda repo, run: [{"url": URL, "number": 7, "createdAt": "now"}])
    github = SizedGitHub(3)
    [row] = list(ci_requeue.sweep("o/r", github, journal=lambda url, run: recorded(tmp_path, url)))
    if outcome == "queued":
        assert row["outcome"] == "queued"
        assert journal_lines(tmp_path)[-1]["batching"] == {"head": "abc", "files": 3, "exempt": "admitted"}
    else:
        assert row["outcome"] == "refused: small delivery needs checked sibling evidence or an evidenced outage"
        assert not github.enqueued


@pytest.mark.parametrize(
    "record",
    [
        admitted_record(pull=URL + "0"),
        admitted_record(action="dequeue"),
        admitted_record(errors=["enqueue refused"]),
        admitted_record(batching={}),
        admitted_record("older"),
    ],
)
@pytest.mark.feature("delivery-queue-admission")
def test_only_an_error_free_admission_of_this_pull_and_head_counts(record: dict[str, Any], tmp_path: Path) -> None:
    seed(tmp_path, record)
    assert recorded(tmp_path).admitted("abc") == {}


@pytest.mark.feature("delivery-queue-admission")
def test_the_newest_queue_or_priority_admission_is_read(tmp_path: Path) -> None:
    assert recorded(tmp_path).admitted("abc") == {}
    priority = {"head": "abc", "files": 3, "exempt": "priority"}
    seed(tmp_path, admitted_record(), admitted_record(action="priority", batching=priority))
    assert recorded(tmp_path).admitted("abc") == priority
    seed(tmp_path, admitted_record(action="priority", batching=priority), admitted_record())
    assert recorded(tmp_path).admitted("abc") == {"head": "abc", "files": 12, "members": ["first"]}


DECISION = {"head": "abc", "files": 21, "approved_by": "master@sw"}
OVER_CAP = (
    "^delivery exceeds the AGENTIHOOKS_CODEREVIEW_FILELIMIT cap of 20 changed files;"
    " send it to the master, whose checked decision for this head admits it$"
)


@pytest.mark.feature("delivery-queue-admission")
def test_a_master_decision_admits_an_over_cap_head(monkeypatch: pytest.MonkeyPatch) -> None:
    _batched(monkeypatch, [related("first", pr_url=URL, batching_oversize=DECISION)])
    github = SizedGitHub(21)
    result = merge_queue.operate("queue", URL, github)
    assert result["queued"]
    assert result["batching"] == {"head": "abc", "files": 21, "oversize": DECISION, "members": ["first"]}


@pytest.mark.parametrize(
    "decision",
    [
        {**DECISION, "head": "older"},
        {**DECISION, "files": 22},
        {**DECISION, "approved_by": "master@old"},
        {**DECISION, "note": "x"},
        {key: DECISION[key] for key in ("head", "files")},
        "approved",
    ],
)
@pytest.mark.feature("delivery-queue-admission")
def test_a_stale_or_unchecked_over_cap_decision_admits_nothing(decision: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    _batched(monkeypatch, [related("first", pr_url=URL, batching_oversize=decision)])
    github = SizedGitHub(21)
    with pytest.raises(SwarmError, match=OVER_CAP):
        merge_queue.operate("queue", URL, github)
    assert not github.enqueued


@pytest.mark.feature("delivery-queue-admission")
def test_an_over_cap_decision_on_a_sibling_task_admits_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    _batched(monkeypatch, [related("first", pr_url=URL), related("second", batching_oversize=DECISION)])
    with pytest.raises(SwarmError, match=OVER_CAP):
        merge_queue.operate("queue", URL, SizedGitHub(21))


@pytest.mark.feature("delivery-queue-admission")
def test_decided_reads_every_row_without_subjects_and_only_subjects_otherwise() -> None:
    rows = [{"id": "one", "mark": {}}, {"id": "two", "mark": {"ok": 1}}, {"id": "three", "mark": {"ok": 3}}]

    def check(row: Any) -> dict[str, Any]:
        return row["mark"]

    assert delivery_batching.decided(rows, None, check) == {"ok": 1}
    assert delivery_batching.decided(rows, {"one", "three"}, check) == {"ok": 3}
    assert delivery_batching.decided(rows, {"one"}, check) == {}
