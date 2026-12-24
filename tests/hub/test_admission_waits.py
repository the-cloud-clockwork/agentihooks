import json
import re
from threading import Event
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.inbox import store_calls
from scripts.inbox.seats import SeatMemory
from scripts.routing import reservation
from scripts.swarm import launch_check, merge_queue, offer_quota
from scripts.swarm import store as swarm_store
from scripts.swarm.store import AgentRecord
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


@pytest.mark.feature("claim-waits-side-by-side")
def test_the_accounts_are_checked_while_the_agents_of_the_hive_are_still_counted(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked = Event()
    during: list[bool] = []
    accounts, full = offer_quota.accounts, rig.admitter._full

    def read_accounts(*args: Any, **fields: Any) -> Any:
        asked.set()
        return accounts(*args, **fields)

    def count_agents(*args: Any) -> str:
        during.append(asked.wait(10))
        return full(*args)

    monkeypatch.setattr(offer_quota, "accounts", read_accounts)
    monkeypatch.setattr(rig.admitter, "_full", count_agents)

    assert rig.admitter.admit(SLUG, ask()) is not None
    assert during == [True]


@pytest.mark.feature("claim-waits-side-by-side")
def test_one_account_check_of_a_claim_looks_up_the_live_masters_once(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    gates: list[frozenset[str]] = []
    census = Mock(redis=rig.store.redis)
    census.slugs.return_value = [SLUG]
    census.agents.return_value = [
        AgentRecord("master@1-1", "master", "", seat=f"master@{SLUG}", harness="claude", account="first")
    ]
    accounts = offer_quota.accounts

    def read_accounts(environ: dict[str, str], *args: Any, **fields: Any) -> Any:
        gates.extend(reservation.slot_gate(harness, environ).accounts for harness in ("claude", "codex"))
        return accounts(environ, *args, **fields)

    monkeypatch.setattr(swarm_store, "connect", Mock(return_value=census))
    monkeypatch.setattr(offer_quota, "accounts", read_accounts)

    assert rig.admitter.admit(SLUG, ask()) is not None
    assert gates == [frozenset({"first"}), frozenset()]
    assert census.agents.call_count == 1


@pytest.mark.feature("hub-admission-step-timing")
def test_a_claim_granted_in_time_prints_one_line_with_its_milliseconds_and_steps(
    rig: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    rig.admitter.admit(SLUG, ask())

    printed = capsys.readouterr()
    [line] = printed.out.splitlines()
    assert printed.err == ""
    assert line.startswith(
        f"hub: events admission swarm={SLUG} task=t1 hive=hive-a in time: finished after 0 ms release=0 held=0 "
    )
    assert line.endswith(" primed=0 transfer=0")


@pytest.mark.feature("hub-admission-request-counts")
def test_a_claim_line_names_the_store_requests_of_each_step_and_those_made_one_after_another(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    scoped, write, began = SeatMemory.scoped, rig.ledger.update_task, launch_check.begin
    noted = Event()

    def read_notes(*args: Any, **fields: Any) -> Any:
        with store_calls.request():
            pass
        noted.set()
        return scoped(*args, **fields)

    def update_task(*args: Any, **fields: Any) -> Any:
        assert noted.wait(10)
        for _ in range(2):
            with store_calls.request():
                pass
        return write(*args, **fields)

    def begin(*args: Any, **fields: Any) -> Any:
        with store_calls.request():
            pass
        return began(*args, **fields)

    monkeypatch.setattr(SeatMemory, "scoped", read_notes)
    monkeypatch.setattr(rig.ledger, "update_task", update_task)
    monkeypatch.setattr(launch_check, "begin", begin)

    assert rig.admitter.admit(SLUG, ask()) is not None

    line = capsys.readouterr().out.strip()
    assert re.search(r" primed=0 transfer=0 requests ledger=3/2/\d+ rest=1/1/\d+$", line)
