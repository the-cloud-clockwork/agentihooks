"""Writes drop the stamps of items closed over a week ago and keep every other stamp."""

from pathlib import Path
from typing import Any

import pytest

from scripts.swarm_ledger.repository import sqlite
from scripts.swarm_ledger.repository.sqlite import SQLiteLedgerRepository
from tests.swarm_ledger.test_repository_outbox import CONTENT

NOW = 1_800_000_000_000
DAY = 86_400_000
CHAT = {"op": "add", "id": "m1", "thread": "chat", "text": "hello"}


def ledger(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clock: list[int]) -> SQLiteLedgerRepository:
    repo = SQLiteLedgerRepository(tmp_path / "ledgers" / sqlite.DATABASE)
    monkeypatch.setattr(repo.domain, "now_ms", lambda: clock[0])
    repo.create("ledger", CONTENT, "swarm")
    return repo


def stamps(repo: SQLiteLedgerRepository) -> dict[str, Any]:
    return repo.read("ledger", "_meta.stamps")["_meta"].get("stamps", {})


def close(repo: SQLiteLedgerRepository, task_id: str) -> None:
    repo.apply_ops("ledger", changes=[{"path": f"tasks/{task_id}/done", "value": True}])


@pytest.mark.feature("ledger-stamp-retention")
def test_a_write_drops_the_stamps_of_items_closed_over_a_week_ago(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = [NOW - 8 * DAY]
    repo = ledger(tmp_path, monkeypatch, clock)
    close(repo, "t1")
    clock[0] = NOW - DAY
    close(repo, "t2")
    assert {"tasks/t1/done", "tasks/t2/done"} <= set(stamps(repo))
    clock[0] = NOW
    repo.apply_ops("ledger", ops=[CHAT])
    kept = stamps(repo)
    assert "tasks/t1/done" not in kept
    assert {"tasks/t2/done", "chat"} <= set(kept)
