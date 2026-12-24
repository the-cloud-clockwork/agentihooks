import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from hooks import config
from hooks.context import delivery_requirements
from scripts import ci_requeue
from scripts.swarm import change_class, ledger_client, merge_queue, queue_record, readiness
from scripts.swarm.store import SwarmError
from scripts.swarm_ledger import ledger_tasks
from tests.swarm.client_class import client_class
from tests.swarm.test_grouping import task
from tests.swarm.test_merge_queue_direct import URL, GitHub
from tests.swarm.test_merge_queue_direct import no_sleep as no_sleep

pytestmark = pytest.mark.feature("delivery-queue-admission")


@pytest.fixture(autouse=True)
def delivery_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "CODEREVIEW_FILELIMIT", 20)


@pytest.fixture(autouse=True)
def delivery_recovered(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(change_class, "recovered", lambda *_args, **_kwargs: True)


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


@pytest.mark.feature("swarm-related-work-unheld")
def test_claim_admission_lets_a_related_delivery_claim() -> None:
    rows = {row["id"]: row for row in [related("first"), related("second")]}
    snapshot = {"tasks": list(rows.values()), "phases": [], "freezes": []}
    assert readiness.ready(rows["first"], rows, snapshot, {}, "")
    assert readiness.ready(rows["second"], rows, snapshot, {}, "")


@pytest.mark.feature("swarm-groups-only-released")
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


@pytest.mark.feature("swarm-related-work-unheld")
def test_an_open_task_beside_a_claimed_related_task_is_claimable() -> None:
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
    assert readiness.ready(waiting, rows, snapshot, {}, "")
    assert "waiting" in dispatcher._claimable(rows, snapshot, {}, "", set(), (lambda _: True, lambda _: True), "sw")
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
    assert ledger_tasks.apply(document, op, context)
    assert document != before
    assert waiting["claimed_by"] == "engineer@two"
    assert context.refused == []


@pytest.mark.feature("swarm-related-work-unheld")
@pytest.mark.parametrize("has_sibling", [False, True])
def test_atomic_claim_accepts_a_task_with_or_without_a_known_sibling(has_sibling: bool) -> None:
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
    assert ledger_tasks.apply(document, op, context)
    assert document != before
    assert context.refused == []
    assert first["state"] == "claimed"
    assert first["claimed_by"] == "engineer@one"


@pytest.mark.feature("swarm-related-work-unheld")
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


class BatchLedger:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows

    def tasks_targeting(self, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        return [row for row in self.rows if row.get("pr_url") == URL]

    def members(self, slug: str) -> list[dict[str, Any]]:
        assert slug == "sw"
        return [{"id": "master@sw", "role": "orchestrator"}, {"id": "master@old", "role": "member"}]


class SizedGitHub(GitHub):
    def __init__(self, count: int, compared: Any = None, code: int = 0) -> None:
        super().__init__(queue={"id": "queue"}, rollup=True)
        self.count = count
        self.compared = {"files": [{}] * count} if compared is None else compared
        self.code = code
        self.comparisons = 0

    def __call__(self, command: list[str], **kwargs: Any) -> Any:
        if command[2] == "graphql" and command[4] == f"query={merge_queue.ENTRIES}":
            return self.answer(
                command, {"data": {"resource": {"repository": {"mergeQueue": {"entries": {"nodes": []}}}}}}
            )
        if command[2] == "repos/o/r/compare/dev...abc":
            self.comparisons += 1
            return self.answer(command, self.compared, self.code, "gh: Server Error (HTTP 502)")
        return super().__call__(command, **kwargs)

    def pull(self) -> dict[str, Any]:
        row = super().pull()
        row["changedFiles"] = self.count
        row["repository"]["nameWithOwner"] = "o/r"
        return row


def _batched(monkeypatch: pytest.MonkeyPatch, rows: list[dict[str, Any]]) -> None:
    monkeypatch.setenv("AGENTIHOOKS_SWARM", "sw")
    monkeypatch.setattr(ledger_client, "LedgerClient", client_class(BatchLedger(rows)))


@pytest.mark.parametrize("state", ["open", "claimed", "parked", "pr"])
@pytest.mark.feature("swarm-related-work-unheld")
def test_a_related_open_delivery_never_holds_the_queue(state: str, monkeypatch: pytest.MonkeyPatch) -> None:
    _batched(monkeypatch, [related("first", pr_url=URL), related("second", state=state)])
    github = SizedGitHub(9)
    assert merge_queue.operate("queue", URL, github)["queued"]
    assert len(github.enqueued) == 1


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
        match="^delivery exceeds the AGENTIHOOKS_CODEREVIEW_FILELIMIT cap of 20 changed files with 21 against current dev;"
        " send it to the master, whose checked decision for this head admits it$",
    ):
        merge_queue.operate("queue", URL, github)
    assert github.enqueued == []
    assert github.merged == []


@pytest.mark.parametrize("queue", [{"id": "queue"}, None])
@pytest.mark.parametrize("current", [3, 100])
@pytest.mark.feature("delivery-queue-admission")
def test_a_count_reported_from_an_old_base_is_judged_against_current_dev(
    current: int, queue: dict[str, str] | None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(config, "CODEREVIEW_FILELIMIT", 100)
    monkeypatch.delenv("AGENTIHOOKS_SWARM", raising=False)
    github = SizedGitHub(129, {"files": [{}] * current})
    github.queue = queue
    journal = recorded(tmp_path)
    merge_queue.operate("queue", URL, github, journal=journal)
    assert (len(github.enqueued), len(github.merged)) == ((1, 0) if queue else (0, 1))
    assert journal.context["batching"] == {"head": "abc", "files": current}


@pytest.mark.parametrize(
    ("cap", "reported", "listed", "judged"), [(100, 129, 101, 101), (100, 129, 129, 129), (300, 450, 300, 450)]
)
@pytest.mark.feature("delivery-queue-admission")
def test_a_head_truly_above_the_cap_is_refused_with_its_current_count(
    cap: int, reported: int, listed: int, judged: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(config, "CODEREVIEW_FILELIMIT", cap)
    monkeypatch.delenv("AGENTIHOOKS_SWARM", raising=False)
    github = SizedGitHub(reported, {"files": [{}] * listed})
    with pytest.raises(SwarmError, match=f"cap of {cap} changed files with {judged} against current dev;"):
        merge_queue.operate("queue", URL, github)
    assert (github.enqueued, github.merged) == ([], [])


@pytest.mark.parametrize(
    ("compared", "code", "reason"),
    [
        ({"files": [{}]}, 1, "HTTP 502"),
        ({}, 0, "^delivery size against current dev is unverified"),
        ({"files": []}, 0, "^delivery size against current dev is unverified"),
        ({"files": None}, 0, "^delivery size against current dev is unverified"),
        ([{}], 0, "^delivery size against current dev is unverified"),
    ],
)
@pytest.mark.feature("delivery-queue-admission")
def test_a_comparison_without_a_file_list_refuses_the_queue(
    compared: Any, code: int, reason: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("AGENTIHOOKS_SWARM", raising=False)
    github = SizedGitHub(21, compared, code)
    with pytest.raises(SwarmError, match=reason):
        merge_queue.operate("queue", URL, github)
    assert (github.comparisons, github.enqueued, github.merged) == (1, [], [])


@pytest.mark.feature("delivery-queue-admission")
def test_a_reported_count_within_the_cap_reads_no_comparison(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AGENTIHOOKS_SWARM", raising=False)
    github = SizedGitHub(20)
    assert merge_queue.operate("queue", URL, github)["queued"]
    assert github.comparisons == 0


@pytest.mark.feature("delivery-queue-admission")
def test_a_master_decision_names_the_count_against_current_dev(monkeypatch: pytest.MonkeyPatch) -> None:
    _batched(monkeypatch, [related("first", pr_url=URL, batching_oversize=DECISION)])
    result = merge_queue.operate("queue", URL, SizedGitHub(129, {"files": [{}] * 21}))
    assert result["batching"] == {"head": "abc", "files": 21, "oversize": DECISION}


@pytest.mark.feature("delivery-queue-admission")
def test_the_file_cap_comes_from_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "CODEREVIEW_FILELIMIT", 7)
    monkeypatch.delenv("AGENTIHOOKS_SWARM", raising=False)
    over = SizedGitHub(8)
    with pytest.raises(
        SwarmError,
        match="^delivery exceeds the AGENTIHOOKS_CODEREVIEW_FILELIMIT cap of 7 changed files with 8 against current dev;"
        " send it to the master, whose checked decision for this head admits it$",
    ):
        merge_queue.operate("queue", URL, over)
    assert over.enqueued == []
    for count in (1, 7):
        assert merge_queue.operate("queue", URL, SizedGitHub(count))["queued"]


@pytest.mark.parametrize("count", [1, 9])
@pytest.mark.feature("delivery-queue-admission")
def test_a_small_delivery_is_queued_without_a_swarm(count: int, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AGENTIHOOKS_SWARM", raising=False)
    github = SizedGitHub(count)
    assert merge_queue.operate("queue", URL, github)["queued"]
    assert len(github.enqueued) == 1
    over = SizedGitHub(21)
    with pytest.raises(SwarmError, match=OVER_CAP):
        merge_queue.operate("queue", URL, over)
    assert over.enqueued == []


@pytest.mark.feature("delivery-queue-admission")
def test_delivery_context_and_installed_planner_agree() -> None:
    context = delivery_requirements.render(20)
    planner = Path("profiles/package/roles/planner/CLAUDE.md").read_text()
    assert "AGENTIHOOKS_CODEREVIEW_FILELIMIT" in context
    for term in ("AGENTIHOOKS_CODEREVIEW_FILELIMIT", "sibling"):
        assert term in planner
    for text in (context, planner):
        assert "MIN_FILES" not in text
        assert text.lower().count("split") == text.lower().count("never split")
        assert "divide" not in text.lower()
        assert "twenty" not in text.lower()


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
def test_a_pull_request_no_task_owns_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    _batched(monkeypatch, [])
    with pytest.raises(SwarmError, match="^no task of the swarm owns this pull request$"):
        merge_queue.operate("queue", URL, SizedGitHub(12))


@pytest.mark.parametrize(
    "error", [ledger_client.LedgerUnreachable, ledger_client.LedgerRefused, ledger_client.LedgerGone]
)
@pytest.mark.feature("delivery-queue-admission")
def test_an_unreadable_ledger_refuses_the_queue(error: type[SwarmError], monkeypatch: pytest.MonkeyPatch) -> None:
    class Unreadable(BatchLedger):
        def tasks_targeting(self, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
            raise error("ledger down")

    monkeypatch.setenv("AGENTIHOOKS_SWARM", "sw")
    monkeypatch.setattr(ledger_client, "LedgerClient", client_class(Unreadable([related("first", pr_url=URL)])))
    github = SizedGitHub(12)
    with pytest.raises(SwarmError, match="^the tasks owning this pull request are unreadable: ledger down$"):
        merge_queue.operate("queue", URL, github)
    assert not github.enqueued


@pytest.mark.feature("delivery-queue-admission")
def test_queue_admission_uses_explicit_journal_swarm(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[str, str]] = []

    class ScopedLedger(BatchLedger):
        def tasks_targeting(self, slug: str, url: str) -> list[dict[str, Any]]:
            seen.append((slug, url))
            return super().tasks_targeting(slug, url)

    monkeypatch.setenv("AGENTIHOOKS_SWARM", "wrong")
    monkeypatch.setattr(ledger_client, "LedgerClient", client_class(ScopedLedger([related("first", pr_url=URL)])))
    journal = SimpleNamespace(
        context={"swarm": "explicit"}, groups=lambda: [], write=lambda *args, **kwargs: {}, admitted=lambda head: {}
    )
    assert merge_queue.operate("queue", URL, SizedGitHub(9), journal=journal)["queued"]
    assert seen == [("explicit", URL)]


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
    assert journal.context["batching"] == {"head": "abc", "files": 9}
    assert len(github.merged) == 1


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
    with pytest.raises(SwarmError, match="^no task of the swarm owns this pull request$"):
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


@pytest.mark.parametrize(("head", "kept"), [("abc", {"exempt": "admitted"}), ("older", {})])
@pytest.mark.feature("delivery-queue-admission")
def test_the_requeue_sweep_keeps_an_admission_only_on_the_same_head(
    head: str, kept: dict[str, str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("AGENTIHOOKS_SWARM", raising=False)
    seed(tmp_path, admitted_record(head))
    monkeypatch.setattr(ci_requeue, "candidates", lambda repo, run: [{"url": URL, "number": 7, "createdAt": "now"}])
    github = SizedGitHub(3)
    [row] = list(ci_requeue.sweep("o/r", github, journal=lambda url, run: recorded(tmp_path, url)))
    assert row["outcome"] == "queued"
    assert journal_lines(tmp_path)[-1]["batching"] == {"head": "abc", "files": 3, **kept}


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
    "^delivery exceeds the AGENTIHOOKS_CODEREVIEW_FILELIMIT cap of 20 changed files with 21 against current dev;"
    " send it to the master, whose checked decision for this head admits it$"
)


@pytest.mark.feature("delivery-queue-admission")
def test_a_master_decision_admits_an_over_cap_head(monkeypatch: pytest.MonkeyPatch) -> None:
    _batched(monkeypatch, [related("first", pr_url=URL, batching_oversize=DECISION)])
    github = SizedGitHub(21)
    result = merge_queue.operate("queue", URL, github)
    assert result["queued"]
    assert result["batching"] == {"head": "abc", "files": 21, "oversize": DECISION}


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
def test_a_decision_on_a_second_owning_task_admits_the_head(monkeypatch: pytest.MonkeyPatch) -> None:
    rows = [related("first", pr_url=URL), related("second", pr_url=URL, batching_oversize=DECISION)]
    _batched(monkeypatch, rows)
    result = merge_queue.operate("queue", URL, SizedGitHub(21))
    assert result["batching"] == {"head": "abc", "files": 21, "oversize": DECISION}
