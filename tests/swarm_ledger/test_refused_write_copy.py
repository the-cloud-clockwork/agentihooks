"""A write that is refused gives the writer's kept copy back, so the next write copies no whole ledger under the lock."""

import copy
from pathlib import Path
from typing import Any, cast

import pytest

from scripts.swarm_ledger.repository import entry as entry_module
from scripts.swarm_ledger.repository import sqlite
from tests.swarm_ledger import test_writer_stamps
from tests.swarm_ledger.test_repository_outbox import CHAT, CLAIM, store

pytestmark = pytest.mark.unit
ENTRY = cast(Any, entry_module.Entry)
STORE = cast(Any, sqlite.SQLiteLedgerRepository)
STAMPS = cast(Any, test_writer_stamps)
SECOND = {**CHAT, "id": "m2", "text": "again"}


class Refusing:
    """A gate that applies the operation, changes the ledger in every other way a write can, then refuses."""

    def __init__(self, changes: bool = True) -> None:
        self.changes = changes

    def apply(self, doc: dict[str, Any], op: dict[str, Any], ctx: Any, apply_op: Any) -> bool:
        if self.changes:
            apply_op(doc, op, ctx)
            doc["tasks"][0]["title"] = "refused"
            doc["tasks"].reverse()
            doc["tasks"].pop()
            doc["phases"].insert(0, {"id": "refused"})
            doc["refused"] = "refused"
            del doc["overview"]
            ctx.meta["members"]["refused"] = {}
            ctx.meta["events"].clear()
            ctx.meta["stamps"].clear()
        raise ValueError("revision conflict")


def refused(repo: Any, gate: Refusing) -> None:
    with pytest.raises(ValueError, match="revision conflict"):
        repo.apply_ops("ledger", ops=[CHAT], gate=gate)


def warm(tmp_path: Path) -> Any:
    repo = cast(Any, store(tmp_path))
    repo.apply_ops("ledger", ops=[CLAIM])
    return repo


@pytest.mark.feature("ledger-refused-write-keeps-copy")
@pytest.mark.parametrize("changes", [False, True])
def test_the_write_after_a_refused_one_copies_no_whole_ledger(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, changes: bool
) -> None:
    repo = warm(tmp_path)
    refused(repo, Refusing(changes))
    refused(repo, Refusing(changes))
    whole: list[object] = []
    real = ENTRY.for_write

    def counting(self: Any) -> dict[str, Any]:
        if self.writer is None:
            whole.append(self)
        return real(self)

    monkeypatch.setattr(entry_module.Entry, "for_write", counting)
    repo.apply_ops("ledger", ops=[SECOND])
    assert whole == []


@pytest.mark.feature("ledger-refused-write-keeps-copy")
def test_a_refused_first_write_of_a_process_leaves_the_copy_it_made(tmp_path: Path) -> None:
    repo = STORE(warm(tmp_path).path)
    entry = STAMPS.cached(repo)
    assert entry.writer is None
    refused(repo, Refusing())
    assert STAMPS.cached(repo) is entry
    assert entry.writer == entry.state


@pytest.mark.feature("ledger-refused-write-keeps-copy")
def test_the_copy_given_back_is_the_stored_ledger_and_shares_only_stamp_records(tmp_path: Path) -> None:
    repo = warm(tmp_path)
    entry = STAMPS.cached(repo)
    before = copy.deepcopy(entry.state)
    kept = entry.writer["tasks"][1]
    refused(repo, Refusing())
    assert STAMPS.cached(repo) is entry
    assert entry.state == entry.writer == before
    assert list(entry.writer) == list(before)
    assert list(entry.writer["_meta"]) == list(before["_meta"])
    assert entry.writer["tasks"][1] is kept
    stamps = {id(record) for record in entry.state["_meta"]["stamps"].values()}
    assert stamps
    assert set(STAMPS.containers(entry.writer, {})) & set(STAMPS.containers(entry.state, {})) <= stamps
    assert entry.writer["_meta"]["stamps"] is not entry.state["_meta"]["stamps"]


@pytest.mark.feature("ledger-refused-write-keeps-copy")
def test_no_refused_change_reaches_the_ledger_with_the_next_write(tmp_path: Path) -> None:
    twin = warm(tmp_path / "twin")
    repo = warm(tmp_path)
    refused(repo, Refusing())
    for each in (twin, repo):
        each.apply_ops("ledger", ops=[SECOND])
    stored = STORE(repo.path).get_document("ledger")
    expected = twin.get_document("ledger")
    assert stored == repo.get_document("ledger")
    assert {key: stored[key] for key in stored if key != "_meta"}.keys() == expected.keys() - {"_meta"}
    assert [task["title"] for task in stored["tasks"]] == [task["title"] for task in expected["tasks"]]
    assert [message["id"] for message in stored["chat"]] == [message["id"] for message in expected["chat"]]
    assert "refused" not in stored["_meta"].get("members", {})
    assert stored["_meta"]["rev"] == expected["_meta"]["rev"]


@pytest.mark.feature("ledger-refused-write-keeps-copy")
def test_a_write_of_another_process_after_a_refused_one_is_not_lost(tmp_path: Path) -> None:
    repo = warm(tmp_path)
    refused(repo, Refusing())
    other = STORE(repo.path)
    other.apply_ops("ledger", ops=[CHAT])
    repo.apply_ops("ledger", ops=[SECOND])
    stored = STORE(repo.path).get_document("ledger")
    assert [message["text"] for message in stored["chat"]][-2:] == ["hello", "again"]
    assert stored == repo.get_document("ledger")


@pytest.mark.feature("ledger-refused-write-keeps-copy")
def test_a_write_that_fails_while_it_is_stored_gives_the_copy_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = warm(tmp_path)
    entry = STAMPS.cached(repo)

    def broken(slug: str, state: dict[str, Any]) -> dict[str, Any]:
        raise RuntimeError("summary failed")

    monkeypatch.setattr(sqlite, "summarize", broken)
    with pytest.raises(RuntimeError, match="summary failed"):
        repo.apply_ops("ledger", ops=[CHAT])
    assert entry.writer == entry.state
