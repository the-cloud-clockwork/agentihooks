"""Feature tests for the review pass retiring an older merge group review once a newer group of the same pull
request is known, on its event and in its bounded backfill."""

from typing import Any

import pytest

from scripts.events.config import BusConfig
from scripts.events.memory import open_bus
from scripts.review import record
from tests.review.fakes import store
from tests.tick.steps.test_review_close import ClosingLedger, scoped, task
from tests.tick.steps.test_review_queue import PULL, REPO, SLUG, doc, publish, review, run

pytestmark = pytest.mark.unit

REASON = "A newer merge group for this pull request supersedes this review."


def group(found: Any, head: str, number: int | None = 7, repository: str = REPO, **fields: Any) -> dict[str, Any]:
    if number is not None:
        record.remember_group(found, SLUG, record.Group(repository, head, "dev", number))
    return task("mq", {"repository": repository, "head": head, "number": number}, **fields)


def requested(head: str, number: int | None = 7) -> dict[str, Any]:
    return {"repository": REPO, "head": head, "base": "dev", "number": number}


def path(row: dict[str, Any]) -> str:
    return f"tasks/{row['id']}/out_of_scope"


@pytest.mark.feature("review-group-supersede")
def test_a_group_event_leaves_reviews_of_other_pulls_and_unresolved_groups_open() -> None:
    bus, ledger, found = open_bus(BusConfig()), ClosingLedger(), store()
    rows = [
        group(found, "eight", 8),
        group(found, "foreign", 7, f"{REPO}-other"),
        task("pr", {"url": PULL}),
        group(found, "unknown", None),
        group(found, "zero", 0),
    ]
    publish(bus, "merge_group.requested", requested("new"), "new")
    assert len(run(bus, ledger, doc(*rows), found)) == 1
    assert len(ledger.added) == 1
    assert ledger.writes == []


@pytest.mark.feature("review-group-supersede")
def test_a_group_event_naming_no_pull_leaves_unresolved_groups_open() -> None:
    bus, ledger, found = open_bus(BusConfig()), ClosingLedger(), store()
    rows = [group(found, "unknown", None), group(found, "zero", 0)]
    publish(bus, "merge_group.requested", requested("new", None), "new")
    assert len(run(bus, ledger, doc(*rows), found)) == 1
    assert ledger.writes == []


@pytest.mark.feature("review-group-supersede")
def test_a_claimed_older_group_review_is_left_alone() -> None:
    bus, ledger, found = open_bus(BusConfig()), ClosingLedger(), store()
    old = group(found, "old", state="claimed", claimed_by="reviewer")
    publish(bus, "merge_group.requested", requested("new"), "new")
    assert len(run(bus, ledger, doc(old), found)) == 1
    assert ledger.writes == []


@pytest.mark.feature("review-group-supersede")
def test_a_redelivered_older_group_event_never_retires_the_newer_review() -> None:
    bus, ledger, found = open_bus(BusConfig()), ClosingLedger(), store()
    old, new = group(found, "old"), group(found, "new")
    publish(bus, "merge_group.requested", requested("old"), "old")
    run(bus, ledger, doc(old, new), found)
    assert path(new) not in scoped(ledger)
    assert ledger.added == []


@pytest.mark.feature("review-group-supersede")
def test_two_group_events_for_one_pull_leave_only_the_newer_review_open() -> None:
    bus, ledger, found = open_bus(BusConfig()), ClosingLedger(), store()
    publish(bus, "merge_group.requested", requested("first"), "first")
    publish(bus, "merge_group.requested", requested("second"), "second")
    actions = run(bus, ledger, doc(), found)
    assert len(actions) == 3
    assert len(ledger.added) == 2
    assert scoped(ledger) == {f"tasks/{ledger.added[0][1]['task']}/out_of_scope"}
    assert {operation["status"] for operation in ledger.writes} == {REASON}


@pytest.mark.feature("review-group-supersede")
def test_a_newer_group_event_retires_the_older_open_review_of_its_pull(monkeypatch: pytest.MonkeyPatch) -> None:
    bus, ledger, found = open_bus(BusConfig()), ClosingLedger(), store()
    oldest, old, other = group(found, "oldest"), group(found, "old"), group(found, "other", 8)
    calls: list[str] = []
    original = record.groups_of

    def measured(found: Any, slug: str, heads: list[str]) -> dict[str, record.Group | None]:
        calls.extend(heads)
        return original(found, slug, heads)

    monkeypatch.setattr(review(), "BATCH", 1)
    monkeypatch.setattr(record, "groups_of", measured)
    publish(bus, "merge_group.requested", requested("new"), "new")
    actions = run(bus, ledger, doc(oldest, old, other), found)
    assert len(actions) == 3
    assert scoped(ledger) == {path(oldest), path(old)}
    assert {operation["status"] for operation in ledger.writes} == {REASON}
    assert sorted(calls) == ["new", "old", "oldest", "other"]


@pytest.mark.feature("review-group-supersede")
def test_group_pulls_match_across_repository_case() -> None:
    bus, ledger, found = open_bus(BusConfig()), ClosingLedger(), store()
    old = group(found, "old", 7, "https://github.com/Acme/Widgets")
    publish(bus, "merge_group.requested", {**requested("new"), "repository": "https://github.com/ACME/WIDGETS"}, "new")
    run(bus, ledger, doc(old), found)
    assert scoped(ledger) == {path(old)}


@pytest.mark.feature("review-group-supersede")
@pytest.mark.parametrize(
    "newer",
    [{}, {"state": "claimed", "claimed_by": "reviewer"}, {"state": "done"}, {"out_of_scope": True}],
    ids=["open", "claimed", "done", "out-of-scope"],
)
def test_the_backfill_retires_an_older_group_review_beside_a_newer_one(
    newer: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    bus, found = open_bus(BusConfig()), store()
    monkeypatch.setattr(review(), "BATCH", 1)
    rows = [group(found, "older"), group(found, "other", 8), group(found, "newer", **newer)]
    retired: set[str] = set()
    for _ in rows:
        ledger = ClosingLedger()
        review().review_pass(
            bus,
            SLUG,
            doc(*[{**row, "out_of_scope": row.get("out_of_scope", False) or path(row) in retired} for row in rows]),
            ledger,
            0,
            found,
        )
        writes = scoped(ledger)
        assert len(writes) <= 1
        assert {operation["status"] for operation in ledger.writes} <= {REASON}
        retired |= writes
    assert retired == {path(rows[0])}


@pytest.mark.feature("review-group-supersede")
@pytest.mark.parametrize("number", [7, None], ids=["resolved", "unresolved"])
def test_group_supersede_skips_history_before_its_oldest_eligible_review(
    monkeypatch: pytest.MonkeyPatch, number: int | None
) -> None:
    bus, found, ledger = open_bus(BusConfig()), store(), ClosingLedger()
    history = [group(found, f"history-{i}", 8, state="done") for i in range(60)]
    history += [group(found, f"scoped-{i}", 8, out_of_scope=True) for i in range(60)]
    older, newer = group(found, "older", number), group(found, "newer", state="done")
    calls: list[str] = []
    original = record.groups_of

    def measured(found: Any, slug: str, heads: list[str]) -> dict[str, record.Group | None]:
        calls.extend(heads)
        return original(found, slug, heads)

    monkeypatch.setattr(review(), "BATCH", 1)
    monkeypatch.setattr(record, "groups_of", measured)
    review().review_pass(bus, SLUG, doc(*history, older, newer), ledger, 0, found)
    assert scoped(ledger) == ({path(older)} if number else set())
    assert calls == ["newer", "older"]


@pytest.mark.feature("review-group-supersede")
def test_group_supersede_reads_no_groups_without_an_eligible_review(monkeypatch: pytest.MonkeyPatch) -> None:
    bus, found, ledger = open_bus(BusConfig()), store(), ClosingLedger()
    rows = [
        group(found, "done", state="done"),
        group(found, "scoped", out_of_scope=True),
        group(found, "claimed", state="claimed", claimed_by="reviewer"),
        task("pr", {"url": PULL}),
    ]

    def unexpected(found: Any, slug: str, heads: list[str]) -> dict[str, record.Group | None]:
        pytest.fail("Historical group records must not be read without an eligible group review")

    monkeypatch.setattr(record, "groups_of", unexpected)
    assert review().review_pass(bus, SLUG, doc(*rows), ledger, 0, found) == []
    assert ledger.writes == []


@pytest.mark.feature("review-group-supersede")
@pytest.mark.parametrize("reverse", [False, True])
def test_group_supersession_follows_ledger_order_with_interleaved_witnesses(reverse: bool) -> None:
    bus, found, ledger = open_bus(BusConfig()), store(), ClosingLedger()
    history = [group(found, f"history-{i}", 7, state="done") for i in range(120)]
    first, other, missing = group(found, "first"), group(found, "other", 8), group(found, "missing", None)
    completed, last = group(found, "completed", state="done"), group(found, "last")
    rows = [first, other, missing, completed, last]
    review().review_pass(bus, SLUG, doc(*history, *(reversed(rows) if reverse else rows)), ledger, 0, found)
    assert scoped(ledger) == {path(last if reverse else first)}
    assert {operation["status"] for operation in ledger.writes} == {REASON}
