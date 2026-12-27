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
from tests.swarm.test_tests_only_proof import SHA, proof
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

    def close(self) -> dict[str, Any]:
        guard = resources.resource_revision(self.repository.read(LARGE, "tasks/t2"), "tasks/t2")
        op = {"op": "task_update", "id": uuid.uuid4().hex, "by": "swarm", "item": "tasks/t2"}
        payload = {
            "operation_id": uuid.uuid4().hex,
            "ops": [{**op, "fields": {"state": "done", "pr_url": COMMIT}}],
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


@pytest.mark.feature("fix-close-asks-github-unlocked")
def test_a_refused_close_reads_github_before_the_lock_and_keeps_its_words(
    closing: Closing,
    proof: dict[str, Any],  # noqa: F811
) -> None:
    proof["run"]["conclusion"] = "failure"
    reply = closing.close()
    assert len(reply["rejected"]) == 1
    assert any("needs a green dev run that executed its changed tests" in text for text in reply["_meta"]["warnings"])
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
