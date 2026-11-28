from typing import Any

import pytest

from scripts.events.config import BusConfig
from scripts.events.memory import open_bus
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
