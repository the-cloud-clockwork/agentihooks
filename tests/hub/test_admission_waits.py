import json
from threading import Event
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.inbox.seats import SeatMemory
from scripts.swarm import merge_queue
from scripts.swarm_ledger import ledger_workspace
from scripts.swarm_ledger.ledger_workspace import WORK_FOLDER
from tests.hub.test_admission import SLUG, ask, task_copy
from tests.hub.test_admission import rig as rig


@pytest.mark.feature("claim-waits-side-by-side")
def test_the_branch_a_claim_continues_from_is_read_while_the_ledger_write_still_runs(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.store.update(SLUG, repo_origin="github.com/acme/app")
    rig.rows["t1"]["branch"] = "engineer-old"
    asked = Event()
    during: list[bool] = []
    calls: list[dict[str, str]] = []
    write = rig.ledger.update_task

    def graphql(query: str, variables: dict[str, str], run: Any = None, timeout: float = 0) -> dict[str, Any]:
        calls.append(variables)
        asked.set()
        return {"repository": {"b0": {"target": {"oid": "abc123"}}}}

    def update_task(*args: Any, **fields: Any) -> Any:
        during.append(asked.wait(10))
        return write(*args, **fields)

    monkeypatch.setattr(merge_queue, "graphql", graphql)
    monkeypatch.setattr(rig.ledger, "update_task", update_task)

    admitted = rig.admitter.admit(SLUG, ask())

    assert during == [True]
    assert calls == [{"owner": "acme", "name": "app", "b0": "refs/heads/engineer-old"}]
    assert admitted["task"]["reclaim"]["remote_head"] == "abc123"


@pytest.mark.feature("claim-waits-side-by-side")
def test_a_branch_read_that_breaks_beside_a_claim_undoes_the_claim(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.store.update(SLUG, repo_origin="github.com/acme/app")
    rig.rows["t1"]["branch"] = "engineer-old"
    monkeypatch.setattr(merge_queue, "graphql", Mock(side_effect=RuntimeError("broken read")))

    with pytest.raises(RuntimeError, match="broken read"):
        rig.admitter.admit(SLUG, ask())

    assert rig.store.claimant(SLUG, "t1") is None
    assert rig.rows["t1"]["state"] == "open"


@pytest.mark.feature("claim-waits-side-by-side")
def test_the_seat_notes_and_the_copied_work_folder_are_read_while_the_ledger_write_still_runs(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = rig.store.key(SLUG, WORK_FOLDER, "t1")
    rig.store.redis.set(folder, "hive-b")
    rig.store.redis.set(task_copy("hive-b"), json.dumps({"progress.md": "half done"}))
    rig.store.memory.learn("eng-1@sw", "eng@sw-0000", "keep the turn short because others wait", 6_000)
    notes, copied = Event(), Event()
    during: list[bool] = []
    scoped, copy_key, write = SeatMemory.scoped, ledger_workspace.task_files_key, rig.ledger.update_task

    def read_notes(*args: Any, **fields: Any) -> Any:
        notes.set()
        return scoped(*args, **fields)

    def read_copy(*args: Any) -> str:
        copied.set()
        return copy_key(*args)

    def update_task(*args: Any, **fields: Any) -> Any:
        during.extend((notes.wait(10), copied.wait(10)))
        return write(*args, **fields)

    monkeypatch.setattr(SeatMemory, "scoped", read_notes)
    monkeypatch.setattr(ledger_workspace, "task_files_key", read_copy)
    monkeypatch.setattr(rig.ledger, "update_task", update_task)

    task = rig.admitter.admit(SLUG, ask())["task"]

    assert during == [True, True]
    assert [note["text"] for note in task["learned"]] == ["keep the turn short because others wait"]
    assert task["hive_seeds"]["progress.md"] == "half done"
    assert "steering.md" in task["hive_seeds"]
