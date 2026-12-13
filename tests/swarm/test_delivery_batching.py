from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from urllib.parse import parse_qs, urlsplit

import pytest

from hooks.context import delivery_requirements
from scripts.swarm import delivery_batching, delivery_relations, grouping, ledger_client, merge_queue, readiness
from scripts.swarm.store import SwarmConfig, SwarmError
from scripts.swarm_ledger import ledger_groups, ledger_tasks
from tests.swarm.client_class import client_class
from tests.swarm.test_grouping import GroupLedger, doc, ids, task
from tests.swarm.test_grouping import store as store
from tests.swarm.test_merge_queue_direct import URL, GitHub
from tests.swarm.test_merge_queue_direct import no_sleep as no_sleep
from tests.swarm_ledger.test_delivery_siblings import row

pytestmark = pytest.mark.feature("related-delivery-batching")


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
@pytest.mark.feature("related-delivery-batching")
def test_candidates_include_related_in_flight_work(state: str) -> None:
    owner = related("owner", state=state, claimed_by="engineer@one", branch="owner")
    waiting = related("waiting")
    assert ids(grouping.candidates(doc(owner, waiting))) == [["owner", "waiting"]]


@pytest.mark.feature("related-delivery-batching")
def test_a_shared_phase_without_a_relation_is_not_a_sibling() -> None:
    first = task("first", territory=(), phase="phase", repository_ids=["github.com/o/r"])
    second = task("second", territory=(), phase="phase", repository_ids=["github.com/o/r"])
    assert list(grouping.candidates(doc(first, second))) == []


@pytest.mark.feature("related-delivery-batching")
def test_equal_territories_in_separate_repositories_are_not_siblings() -> None:
    first = related("first")
    second = related("second")
    second["repository_ids"] = ["github.com/other/r"]
    assert list(grouping.candidates(doc(first, second))) == []


@pytest.mark.feature("related-delivery-batching")
def test_deterministic_grouping_does_not_need_a_classifier(store: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    rows = [related("first"), related("second")]
    ledger = GroupLedger(rows)
    monkeypatch.setattr(grouping, "confirm", lambda *_: None)
    grouping.group_pass(
        "sw", SwarmConfig("sw", "/repo", max_eng=0, max_ci=0, autonomy="delegate"), store, ledger, doc(*rows)
    )
    assert ledger.groups == [("first", ["second"])]


@pytest.mark.feature("related-delivery-batching")
def test_claim_admission_holds_an_unfolded_sibling_delivery() -> None:
    rows = {row["id"]: row for row in [related("first"), related("second")]}
    snapshot = {"tasks": list(rows.values()), "phases": [], "freezes": []}
    assert not readiness.ready(rows["second"], rows, snapshot, {}, "")


@pytest.mark.feature("related-delivery-batching")
def test_claim_admission_keeps_a_checked_grouped_delivery() -> None:
    rows = {
        row["id"]: row for row in [related("first", group_members=["second"]), related("second", merged_into="first")]
    }
    snapshot = {"tasks": list(rows.values()), "phases": [], "freezes": []}
    assert readiness.ready(rows["first"], rows, snapshot, {}, "")
    assert not readiness.ready(rows["second"], rows, snapshot, {}, "")


@pytest.mark.feature("related-delivery-batching")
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


@pytest.mark.feature("related-delivery-batching")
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


@pytest.mark.feature("related-delivery-batching")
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
    context = cast(Any, SimpleNamespace(refused=[], stamp=lambda *_: None, record=lambda *args, **kwargs: None))
    assert ledger_groups.apply(document, op, context)
    assert owner["group_members"] == ["waiting"]
    assert waiting["merged_into"] == "owner"
    for saved, original in zip([owner, waiting], before):
        for field in ("description", "proof", "claimed_by", "branch"):
            assert saved.get(field) == original.get(field)
    applied = deepcopy(document)
    ledger_groups.apply(document, op, context)
    assert document == applied
    assert context.refused == []


@pytest.mark.feature("related-delivery-batching")
def test_stale_transfer_refuses_without_changing_any_scope() -> None:
    owner = related(
        "owner", state="claimed", claimed_by="engineer@replacement", claim_generation=2, branch="replacement"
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
                {**owner, "claimed_by": "engineer@one", "claim_generation": 1, "branch": "owner"}
            ),
            "waiting": delivery_batching.fence(waiting),
        },
    }
    context = cast(Any, SimpleNamespace(refused=[], stamp=lambda *_: None, record=lambda *args, **kwargs: None))
    assert not ledger_groups.apply(document, op, context)
    assert document == before
    assert context.refused


class BatchLedger:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows

    def tasks_targeting(self, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        return [self.rows[0]]

    def delivery_siblings(self, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        return self.rows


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


@pytest.mark.parametrize("state", ["open", "claimed", "parked", "pr"])
@pytest.mark.feature("related-delivery-batching")
def test_nine_file_sibling_delivery_never_mutates_queue(state: str, monkeypatch: pytest.MonkeyPatch) -> None:
    rows = [related("first", pr_url=URL), related("second", state=state)]
    monkeypatch.setenv("AGENTIHOOKS_SWARM", "sw")
    monkeypatch.setattr(ledger_client, "LedgerClient", client_class(BatchLedger(rows)))
    github = SizedGitHub(9)
    with pytest.raises(SwarmError, match="sibling"):
        merge_queue.operate("queue", URL, github)
    assert github.enqueued == []
    assert github.merged == []


@pytest.mark.parametrize("count", [10, 20])
@pytest.mark.feature("related-delivery-batching")
def test_compliant_file_counts_keep_existing_enqueue(count: int) -> None:
    github = SizedGitHub(count)
    result = merge_queue.operate("queue", URL, github)
    assert result["queued"]
    assert len(github.enqueued) == 1
    assert github.merged == []


@pytest.mark.feature("related-delivery-batching")
def test_twenty_one_file_delivery_is_refused_before_mutation() -> None:
    github = SizedGitHub(21)
    with pytest.raises(SwarmError, match="20"):
        merge_queue.operate("queue", URL, github)
    assert github.enqueued == []
    assert github.merged == []


@pytest.mark.feature("related-delivery-batching")
def test_checked_isolated_small_delivery_is_admitted(monkeypatch: pytest.MonkeyPatch) -> None:
    rows = [related("first", pr_url=URL)]
    monkeypatch.setenv("AGENTIHOOKS_SWARM", "sw")
    monkeypatch.setattr(ledger_client, "LedgerClient", client_class(BatchLedger(rows)))
    github = SizedGitHub(9)
    assert merge_queue.operate("queue", URL, github)["queued"]


@pytest.mark.feature("related-delivery-batching")
def test_a_hotfix_title_does_not_waive_siblings(monkeypatch: pytest.MonkeyPatch) -> None:
    rows = [related("first", pr_url=URL, title="urgent outage hotfix"), related("second")]
    monkeypatch.setenv("AGENTIHOOKS_SWARM", "sw")
    monkeypatch.setattr(ledger_client, "LedgerClient", client_class(BatchLedger(rows)))
    github = SizedGitHub(9)
    with pytest.raises(SwarmError, match="sibling"):
        merge_queue.operate("queue", URL, github)
    assert not github.enqueued


@pytest.mark.feature("related-delivery-batching")
def test_delivery_context_and_installed_planner_agree() -> None:
    context = delivery_requirements.render(20)
    planner = Path("profiles/package/roles/planner/CLAUDE.md").read_text()
    for term in ("ten", "twenty", "sibling", "outage", "padding"):
        assert term in context.lower()
        assert term in planner.lower()


@pytest.mark.feature("related-delivery-batching")
def test_a_small_sibling_delivery_cannot_squash(monkeypatch: pytest.MonkeyPatch) -> None:
    rows = [related("first", pr_url=URL), related("second", state="pr")]
    monkeypatch.setenv("AGENTIHOOKS_SWARM", "sw")
    monkeypatch.setattr(ledger_client, "LedgerClient", client_class(BatchLedger(rows)))
    github = SizedGitHub(9)
    github.queue = None
    with pytest.raises(SwarmError, match="sibling"):
        merge_queue.operate("queue", URL, github)
    assert not github.enqueued
    assert not github.merged


@pytest.mark.feature("related-delivery-batching")
def test_checked_outage_admission_records_its_evidence(monkeypatch: pytest.MonkeyPatch) -> None:
    outage = {
        "incident": "https://status.example/incidents/one",
        "evidence": "https://status.example/proofs/one",
        "head": "abc",
        "approved_by": "master@sw",
    }
    rows = [related("first", pr_url=URL, batching_outage=outage), related("second")]
    monkeypatch.setenv("AGENTIHOOKS_SWARM", "sw")
    monkeypatch.setattr(ledger_client, "LedgerClient", client_class(BatchLedger(rows)))
    result = merge_queue.operate("queue", URL, SizedGitHub(9))
    assert result["queued"]
    assert result["batching"]["outage"] == outage


@pytest.mark.feature("related-delivery-batching")
def test_late_sibling_invalidates_a_solo_admission(monkeypatch: pytest.MonkeyPatch) -> None:
    rows = [related("first", pr_url=URL)]
    monkeypatch.setenv("AGENTIHOOKS_SWARM", "sw")
    monkeypatch.setattr(ledger_client, "LedgerClient", client_class(BatchLedger(rows)))
    github = SizedGitHub(9)

    def arrive(head: str) -> None:
        assert head == "abc"
        rows.append(related("late", state="claimed", claimed_by="engineer@two"))

    with pytest.raises(SwarmError, match="sibling"):
        merge_queue.operate("queue", URL, github, admit=arrive)
    assert not github.enqueued
    assert not github.merged


@pytest.mark.feature("related-delivery-batching")
def test_missing_size_is_never_an_isolated_exception(monkeypatch: pytest.MonkeyPatch) -> None:
    class Unmeasured(SizedGitHub):
        def pull(self) -> dict[str, Any]:
            row = super().pull()
            row.pop("changedFiles")
            return row

    rows = [related("first", pr_url=URL)]
    monkeypatch.setenv("AGENTIHOOKS_SWARM", "sw")
    monkeypatch.setattr(ledger_client, "LedgerClient", client_class(BatchLedger(rows)))
    github = Unmeasured(9)
    with pytest.raises(SwarmError, match="size"):
        merge_queue.operate("queue", URL, github)
    assert not github.enqueued
    assert not github.merged


@pytest.mark.feature("related-delivery-batching")
def test_incomplete_sibling_evidence_holds_small_delivery(monkeypatch: pytest.MonkeyPatch) -> None:
    rows = [related("first", pr_url=URL), {"id": "unknown", "batching_unknown": 1}]
    monkeypatch.setenv("AGENTIHOOKS_SWARM", "sw")
    monkeypatch.setattr(ledger_client, "LedgerClient", client_class(BatchLedger(rows)))
    github = SizedGitHub(9)
    with pytest.raises(SwarmError, match="evidence"):
        merge_queue.operate("queue", URL, github)
    assert not github.enqueued
    assert not github.merged


@pytest.mark.feature("related-delivery-batching")
def test_shared_policy_preserves_legacy_claims_and_holds_known_siblings() -> None:
    from scripts.swarm import delivery_batching

    alone = task("alone", territory=())
    assert delivery_batching.claim_view([alone]) == {"alone"}
    siblings = [related("first"), related("second")]
    assert delivery_batching.claim_view(siblings) == set()
    siblings[0]["group_members"] = ["second"]
    siblings[1]["merged_into"] = "first"
    assert delivery_batching.claim_view(siblings) == {"first"}


@pytest.mark.feature("related-delivery-batching")
def test_intended_file_count_is_a_union_and_missing_estimates_preserve_claims() -> None:
    from scripts.swarm import delivery_batching

    first = related("first")
    second = related("second")
    first["intended_files"] = ["scripts/one.py", "./scripts/two.py"]
    second["intended_files"] = ["scripts/two.py"]
    assert delivery_batching.intended([first, second]) == {"scripts/one.py", "scripts/two.py"}
    first.pop("intended_files")
    assert delivery_batching.claim_view([first]) == {"first"}


@pytest.mark.feature("related-delivery-batching")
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
            task("late", territory=["scripts/swarm/queue.py"], phase="phase", state="pr", claimed_by="engineer@two")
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


@pytest.mark.feature("related-delivery-batching")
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
    context = cast(Any, SimpleNamespace(refused=[], stamp=lambda *_: None, record=lambda *args, **kwargs: None))
    ledger_groups.check(op)
    result = ledger_groups.apply(document, op, context)
    if ack == "accepted":
        assert result
        assert lead["group_transfers"] == op["transfers"]
        assert member["merged_into"] == "lead"
        if nested:
            assert active["merged_into"] == "member"
        for saved, original in zip(rows, before["tasks"]):
            for field in ("description", "proof", "claimed_by", "branch", "claim_generation"):
                assert saved.get(field) == original.get(field)
    else:
        assert not result
        assert document == before
        assert any("acknowledgment" in reason for reason in context.refused)


@pytest.mark.feature("related-delivery-batching")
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
    context = cast(Any, SimpleNamespace(refused=[], stamp=lambda *_: None, record=lambda *args, **kwargs: None))
    assert not ledger_groups.apply(document, op, context)
    assert document == before
    assert context.refused


@pytest.mark.feature("related-delivery-batching")
@pytest.mark.parametrize("has_sibling", [False, True])
def test_queue_admission_uses_explicit_journal_swarm(monkeypatch: pytest.MonkeyPatch, has_sibling: bool) -> None:
    rows = [related("first", pr_url=URL)]
    if has_sibling:
        rows.append(related("second"))
    seen: list[str] = []

    class ScopedLedger(BatchLedger):
        def tasks_targeting(self, slug: str, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
            seen.append(slug)
            return super().tasks_targeting(slug, *args, **kwargs)

        def delivery_siblings(self, slug: str, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
            seen.append(slug)
            return super().delivery_siblings(slug, *args, **kwargs)

    monkeypatch.setenv("AGENTIHOOKS_SWARM", "wrong")
    monkeypatch.setattr(ledger_client, "LedgerClient", client_class(ScopedLedger(rows)))
    journal = SimpleNamespace(context={"swarm": "explicit"}, groups=lambda: [], write=lambda *args, **kwargs: {})
    github = SizedGitHub(9)
    if has_sibling:
        with pytest.raises(SwarmError, match="sibling"):
            merge_queue.operate("queue", URL, github, journal=journal)
        assert not github.enqueued
    else:
        assert merge_queue.operate("queue", URL, github, journal=journal)["queued"]
    assert seen == ["explicit", "explicit"]


@pytest.mark.feature("related-delivery-batching")
def test_large_component_folds_in_bounded_writes_without_an_intermediate_claim(store: Any) -> None:
    rows = [related(f"t{n}") for n in range(7)]
    document = doc(*rows)
    ledger = GroupLedger(rows)
    config = store.config("sw")
    assert grouping.group_pass("sw", config, store, ledger, document) == ["grouped tasks t1, t2, t3, t4 under t0"]
    assert delivery_batching.claim_view(rows) == set()
    assert grouping.group_pass("sw", config, store, ledger, document) == ["grouped tasks t5, t6 under t0"]
    assert delivery_batching.claim_view(rows) == {"t0"}
    assert rows[0]["group_members"] == [f"t{n}" for n in range(1, 7)]


@pytest.mark.feature("related-delivery-batching")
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
    owner = related("owner", state="claimed", claimed_by="engineer@one", claim_generation=1, branch="owner")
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
    context = cast(Any, SimpleNamespace(refused=[], stamp=lambda *_: None, record=lambda *args, **kwargs: None))
    assert not ledger_groups.apply(document, op, context)
    assert document == before
    assert context.refused


@pytest.mark.feature("delivery-sibling-query")
def test_client_uses_one_projected_relation_query(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, str]] = []

    def resource(self: Any, slug: str, path: str) -> list[dict[str, Any]]:
        calls.append((slug, path))
        return [row("lead")]

    monkeypatch.setattr(ledger_client.LedgerClient, "_resource", resource)
    client = ledger_client.LedgerClient()
    result = client.delivery_siblings("sw", "lead")
    assert result[0]["id"] == "lead"
    assert len(calls) == 1
    assert calls[0][0] == "sw"
    target = urlsplit(calls[0][1])
    assert target.path == "tasks"
    assert parse_qs(target.query) == {"siblings": ["lead"], "fields": [",".join(delivery_relations.FIELDS)]}


@pytest.mark.feature("related-delivery-batching")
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


@pytest.mark.feature("related-delivery-batching")
def test_readiness_snapshot_preserves_dynamic_generation_reads() -> None:
    from types import SimpleNamespace
    from typing import cast

    from scripts.swarm import readiness
    from tests.chaos.hive import OfferedRows

    generations: dict[str, Any] = {}
    rows = OfferedRows({"alone": task("alone", territory=())}, lambda: cast(Any, SimpleNamespace(get=generations.get)))
    view = readiness.Snapshot("", rows, {"tasks": list(rows.values())}, {}, "", lambda _: False, lambda _: True)
    generations["alone"] = SimpleNamespace(value=2)
    recorded = view.rows.get("alone")
    assert recorded is not None
    assert readiness.generation(recorded) == 2
    assert [readiness.generation(row) for row in view.rows.values()] == [2]
    generations["alone"] = SimpleNamespace(value=3)
    recorded = view.rows.get("alone")
    assert recorded is not None
    assert readiness.generation(recorded) == 3
