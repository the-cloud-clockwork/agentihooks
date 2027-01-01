"""Closing a fix asks GitHub about its landing before the write takes the ledger lock, and never under it."""

import json
import uuid
from pathlib import Path
from typing import Any

import pytest

from scripts.swarm import fresh_proof
from scripts.swarm import store as swarm_store
from scripts.swarm_ledger import ledger_tasks
from scripts.swarm_ledger.api import mutations, resources
from scripts.swarm_ledger.repository.sqlite import SQLiteLedgerRepository
from tests.swarm.test_fresh_proof import redis
from tests.swarm.test_tests_only_proof import OLD, SHA, proof
from tests.swarm_ledger.test_task_update_narrow_write import LARGE, large, services

_fixture = proof
COMMIT = f"https://github.com/o/r/commit/{SHA}"
NAMELESS = "a fix closes only on a registered fresh session check"


class Closing:
    """A ledger with one fix to close, the GitHub reads of its landing and whether each ran under the ledger lock."""

    def __init__(self, repository: SQLiteLedgerRepository, store: Any) -> None:
        self.repository, self.store = repository, store
        self.locked = False
        self.reads: list[bool] = []

    def mark(self, **fields: str) -> None:
        document = self.repository.export_document(LARGE)
        next(task for task in document["tasks"] if task["id"] == "t2").update(fields)
        self.repository.import_document(LARGE, document, replace=True)

    def close(self, link: str = COMMIT) -> dict[str, Any]:
        guard = resources.resource_revision(self.repository.read(LARGE, "tasks/t2"), "tasks/t2")
        op = {"op": "task_update", "id": uuid.uuid4().hex, "by": "swarm", "item": "tasks/t2"}
        payload = {
            "operation_id": uuid.uuid4().hex,
            "ops": [{**op, "fields": {"state": "done", "pr_url": link}}],
            "guards": {"tasks/t2": guard},
        }
        return mutations.apply(services(self.repository, []), LARGE, "", payload)


@pytest.fixture
def closing(tmp_path: Path, proof: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> Closing:  # noqa: F811
    store = redis()
    monkeypatch.setattr(swarm_store, "connect", lambda environ=None: swarm_store.RedisStore(store))
    repository = large(tmp_path, tasks=3)
    found = Closing(repository, store)
    found.mark(change="fix", repairs="x")
    read, write = fresh_proof._read, SQLiteLedgerRepository._write
    entry = SQLiteLedgerRepository._entry

    def held(self: SQLiteLedgerRepository, connection: Any, slug: str, reader: bool = False) -> Any:
        found.locked = not reader
        return entry(self, connection, slug, reader)

    def noted(path: str) -> Any:
        found.reads.append(found.locked)
        return read(path)

    def written(self: SQLiteLedgerRepository, *args: Any) -> Any:
        try:
            return write(self, *args)
        finally:
            found.locked = False

    monkeypatch.setattr(SQLiteLedgerRepository, "_entry", held)
    monkeypatch.setattr(SQLiteLedgerRepository, "_write", written)
    monkeypatch.setattr(fresh_proof, "_read", noted)
    return found


@pytest.mark.feature("fix-close-asks-github-unlocked")
def test_a_tests_only_fix_closes_with_every_github_read_before_the_lock(closing: Closing) -> None:
    assert closing.close()["rejected"] == []
    assert closing.repository.read(LARGE, "tasks/t2")["tasks"][0]["state"] == "done"
    assert closing.reads
    assert not any(closing.reads)


@pytest.mark.feature("tests-only-fix-closes-on-dev-tests")
def test_a_task_added_event_excludes_an_older_landing_with_a_reused_id(
    closing: Closing, proof: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    document = closing.repository.export_document(LARGE)
    document["_meta"]["events"].append(
        {"rev": 1, "at": 1766534400000, "by": "swarm", "kind": "added", "target": "tasks/t2"}
    )
    closing.repository.import_document(LARGE, document, replace=True)
    proof["earlier"] = [{"sha": OLD, "commit": {"message": "first fix task t2"}}]
    read = fresh_proof._read

    def history(path: str) -> Any:
        rows = read(path)
        if "commits?" in path and "since=2025-12-24T00%3A00%3A00%2B00%3A00" in path:
            return [row for row in rows if row["sha"] == SHA]
        return rows

    monkeypatch.setattr(fresh_proof, "_read", history)
    assert closing.close()["rejected"] == []
    task = closing.repository.read(LARGE, "tasks/t2")["tasks"][0]
    assert task["state"] == "done"
    assert "_history_since" not in task
    assert any("since=2025-12-24" in path for path in proof["reads"])


@pytest.mark.feature("tests-only-fix-closes-on-dev-tests")
@pytest.mark.parametrize(
    "event",
    [
        None,
        {"kind": "updated", "target": "tasks/t2", "at": 1766534400000},
        {"kind": "added", "target": "tasks/t1", "at": 1766534400000},
        {"kind": "added", "target": "tasks/t2", "at": 0},
    ],
)
def test_unknown_task_creation_keeps_the_complete_landing_history(
    closing: Closing, proof: dict[str, Any], event: dict[str, Any] | None
) -> None:
    document = closing.repository.export_document(LARGE)
    document["_meta"]["events"] = [{"rev": 1, "by": "swarm", **event}] if event else []
    closing.repository.import_document(LARGE, document, replace=True)
    proof["earlier"] = [{"sha": OLD, "commit": {"message": "first fix task t2"}}]
    reply = closing.close()
    assert len(reply["rejected"]) == 1
    assert any(NAMELESS in text for text in reply["_meta"]["warnings"])
    history = [path for path in proof["reads"] if "commits?" in path]
    assert history and all("since=" not in path for path in history)


@pytest.mark.feature("fix-close-asks-github-unlocked")
def test_a_refused_close_reads_github_before_the_lock_and_keeps_its_words(
    closing: Closing,
    proof: dict[str, Any],  # noqa: F811
) -> None:
    proof["run"]["conclusion"] = "failure"
    reply = closing.close()
    assert len(reply["rejected"]) == 1
    assert any(
        "needs a green dev run that executed tests/swarm/test_example.py" in text for text in reply["_meta"]["warnings"]
    )
    assert closing.reads
    assert not any(closing.reads)


@pytest.mark.feature("fix-close-asks-github-unlocked")
def test_a_product_landing_still_needs_its_check(closing: Closing, proof: dict[str, Any]) -> None:  # noqa: F811
    proof["files"].append({"filename": "scripts/product.py"})
    reply = closing.close()
    assert len(reply["rejected"]) == 1
    assert any(NAMELESS in text for text in reply["_meta"]["warnings"])
    assert not any(closing.reads)


@pytest.mark.feature("fix-close-asks-github-unlocked")
def test_the_locked_check_without_an_answer_refuses_and_asks_nobody(closing: Closing) -> None:
    task = {"id": "t2", "change": "fix", "pr_url": COMMIT}
    assert NAMELESS in ledger_tasks.fresh_refusal(LARGE, task)
    assert closing.reads == []


@pytest.mark.feature("fix-close-asks-github-unlocked")
def test_an_answer_serves_only_the_write_it_was_asked_for(closing: Closing) -> None:
    assert closing.close()["rejected"] == []
    task = closing.repository.read(LARGE, "tasks/t2")["tasks"][0]
    asked = len(closing.reads)
    assert NAMELESS in ledger_tasks.fresh_refusal(LARGE, task)
    assert len(closing.reads) == asked


@pytest.mark.feature("fix-close-asks-github-unlocked")
def test_a_passed_receipt_asks_github_nothing(closing: Closing) -> None:
    check = "fresh-receipt-rule"
    receipt = {"passed": True, "check": check, "pr_url": COMMIT, "started_ms": 2, "published_ms": 1}
    closing.store.hset(fresh_proof.RECEIPTS, f"{LARGE}/t2", json.dumps(receipt))
    closing.mark(fresh_check=check)
    assert closing.close()["rejected"] == []
    assert closing.reads == []


@pytest.mark.feature("fix-close-asks-github-unlocked")
def test_a_receipt_of_a_check_nobody_lists_still_closes_on_the_green_tests(
    closing: Closing, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(fresh_proof, "served", lambda kept_s=0: None)
    receipt = {"passed": True, "check": "unlisted", "pr_url": COMMIT, "started_ms": 2, "published_ms": 1}
    closing.store.hset(fresh_proof.RECEIPTS, f"{LARGE}/t2", json.dumps(receipt))
    closing.mark(fresh_check="unlisted")
    assert closing.close()["rejected"] == []
    assert closing.reads
    assert not any(closing.reads)
