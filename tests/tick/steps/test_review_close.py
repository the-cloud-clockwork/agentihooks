import json
from typing import Any

import pytest

from scripts.events.bus import StateEntry
from scripts.events.config import BusConfig
from scripts.events.memory import open_bus
from scripts.hub import pulls
from scripts.review import record
from tests.review.fakes import store
from tests.tick.steps.test_review_queue import NOW, PULL, REPO, SLUG, Ledger, doc, publish, review, run

pytestmark = pytest.mark.unit


class ClosingLedger(Ledger):
    def __init__(self) -> None:
        super().__init__()
        self.writes: list[dict[str, Any]] = []

    def _call(self, slug: str, ops: list[dict[str, Any]]) -> dict[str, Any]:
        assert slug == SLUG
        self.writes.extend(ops)
        return {}


def task(short: str, data: dict[str, Any], **fields: Any) -> dict[str, Any]:
    row = review().review_task(short, data, doc())
    row["id"] = row.pop("task")
    return {**row, "state": "open", "claimed_by": "", **fields}


def scoped(ledger: ClosingLedger) -> set[str]:
    writes = [op for op in ledger.writes if op["op"] == "set"]
    assert all(op["value"] is True and op.get("status") for op in writes)
    return {op["path"] for op in writes}


@pytest.mark.feature("swarm-review-close")
def test_opened_pull_still_queues_one_review() -> None:
    bus, ledger = open_bus(BusConfig()), ClosingLedger()
    publish(bus, "pull.opened", {"url": PULL})
    assert len(run(bus, ledger)) == 1
    assert len(ledger.added) == 1
    assert ledger.writes == []


@pytest.mark.feature("swarm-review-close")
@pytest.mark.parametrize("kind", ["pull.merged", "pull.closed"])
def test_terminal_pull_scopes_out_its_pull_and_merge_group_reviews(kind: str) -> None:
    bus, ledger, found = open_bus(BusConfig()), ClosingLedger(), store()
    pull = task("pr", {"url": PULL})
    group = task("mq", {"repository": REPO, "head": "head", "number": 7})
    record.remember_group(found, SLUG, record.Group(REPO, "head", "dev", 7))
    publish(bus, kind, {"url": PULL, "state": kind.split(".")[1], "head": "head", "queued": False})
    actions = run(bus, ledger, doc(pull, group), found)
    assert scoped(ledger) == {f"tasks/{pull['id']}/out_of_scope", f"tasks/{group['id']}/out_of_scope"}
    assert len(actions) == 2
    assert ledger.added == []
    assert run(bus, ledger, doc({**pull, "out_of_scope": True}, {**group, "out_of_scope": True}), found) == []


@pytest.mark.feature("swarm-review-close")
@pytest.mark.parametrize(
    "fields",
    [
        {"state": "claimed", "claimed_by": "reviewer"},
        {"claimed_by": "reviewer"},
        {"state": "done"},
        {"out_of_scope": True},
    ],
)
def test_terminal_pull_leaves_work_outside_open_unclaimed_reviews_unchanged(fields: dict[str, Any]) -> None:
    bus, ledger = open_bus(BusConfig()), ClosingLedger()
    own = task("pr", {"url": PULL}, **fields)
    other = task("pr", {"url": f"{REPO}/pull/8"})
    publish(bus, "pull.merged", {"url": PULL})
    assert run(bus, ledger, doc(own, other)) == []
    assert ledger.writes == []
    assert ledger.added == []


@pytest.mark.feature("swarm-review-close")
def test_terminal_pull_without_review_tasks_writes_nothing() -> None:
    bus, ledger = open_bus(BusConfig()), ClosingLedger()
    publish(bus, "pull.closed", {"url": PULL}, time=NOW)
    assert run(bus, ledger) == []
    assert ledger.writes == []
    assert ledger.added == []


@pytest.mark.feature("swarm-review-close")
def test_newer_release_scopes_out_older_reviews_of_its_repository_only() -> None:
    bus, ledger = open_bus(BusConfig()), ClosingLedger()
    old = task("rel", {"repository": REPO, "tag": "v1.0.0", "url": f"{REPO}/releases/tag/v1.0.0"})
    current = task("rel", {"repository": REPO, "tag": "v2.0.0", "url": f"{REPO}/releases/tag/v2.0.0"})
    newer = task("rel", {"repository": REPO, "tag": "v3.0.0", "url": f"{REPO}/releases/tag/v3.0.0"})
    foreign = task("rel", {"repository": f"{REPO}-other", "tag": "v1", "url": f"{REPO}-other/releases/tag/v1"})
    claimed = task(
        "rel",
        {"repository": REPO, "tag": "v0.9.0", "url": f"{REPO}/releases/tag/v0.9.0"},
        state="claimed",
        claimed_by="reviewer",
    )
    publish(bus, "release.published", {"repository": REPO, "tag": "v2.0.0", "url": f"{REPO}/releases/tag/v2.0.0"})
    assert len(run(bus, ledger, doc(old, current, newer, foreign, claimed))) == 1
    assert scoped(ledger) == {f"tasks/{old['id']}/out_of_scope"}
    assert ledger.added == []


@pytest.mark.feature("swarm-review-close")
def test_backfill_closes_only_terminal_tracked_pulls_and_groups() -> None:
    bus, ledger, found = open_bus(BusConfig()), ClosingLedger(), store()
    rows = [task("pr", {"url": f"{REPO}/pull/{number}"}) for number in (7, 8, 9, 10)]
    group = task("mq", {"repository": REPO, "head": "head", "number": 7})
    record.remember_group(found, SLUG, record.Group(REPO, "head", "dev", 7))
    claimed = task("pr", {"url": f"{REPO}/pull/11"}, claimed_by="reviewer")
    for number, state in ((7, "merged"), (8, "closed"), (9, "open"), (11, "merged")):
        url = f"{REPO}/pull/{number}"
        bus.state(pulls.BUCKET).create(pulls.key(url), json.dumps({"url": url, "state": state}).encode())
    assert len(run(bus, ledger, doc(*rows, group, claimed), found)) == 3
    assert scoped(ledger) == {f"tasks/{row['id']}/out_of_scope" for row in [*rows[:2], group]}
    assert ledger.added == []


@pytest.mark.feature("swarm-review-close")
def test_backfill_bounds_state_reads_and_writes_and_reaches_beyond_open_pulls(monkeypatch: pytest.MonkeyPatch) -> None:
    bus, found = open_bus(BusConfig()), store()
    monkeypatch.setattr(review(), "BATCH", 2)
    rows = sorted([task("pr", {"url": f"{REPO}/pull/{number}"}) for number in range(7, 12)], key=lambda row: row["id"])
    snapshots = bus.state(pulls.BUCKET)
    for index, row in enumerate(rows):
        url = row["description"].split()[4].removesuffix(".")
        snapshots.create(pulls.key(url), json.dumps({"url": url, "state": "open" if index < 2 else "merged"}).encode())
    reads: list[list[str]] = []
    original = snapshots.get_many

    def measured(keys: list[str]) -> list[StateEntry | None]:
        reads.append(keys)
        return original(keys)

    monkeypatch.setattr(snapshots, "get_many", measured)
    retired: set[str] = set()
    for index in range(4):
        ledger = ClosingLedger()
        state = doc(*[{**row, "out_of_scope": f"tasks/{row['id']}/out_of_scope" in retired} for row in rows])
        review().review_pass(bus, SLUG, state, ledger, NOW + index * 60_000, found)
        writes = scoped(ledger)
        assert len(writes) <= 2
        retired |= writes
    assert retired == {f"tasks/{row['id']}/out_of_scope" for row in rows[2:]}
    assert reads and all(len(keys) <= 2 for keys in reads)
