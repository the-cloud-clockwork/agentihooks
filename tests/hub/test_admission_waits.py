import json
import os
import re
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from pathlib import Path
from threading import Event, Thread, get_native_id
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.hub import admission, admission_keys
from scripts.inbox import store_calls
from scripts.inbox.seats import SeatMemory
from scripts.routing import reservation
from scripts.swarm import merge_queue, offer_quota
from scripts.swarm import store as swarm_store
from scripts.swarm.store import AgentRecord
from scripts.swarm_ledger import ledger_workspace
from scripts.swarm_ledger.ledger_workspace import WORK_FOLDER
from scripts.swarm_v2 import masters
from tests.hub.test_admission import SLUG, ask, late_clock, task_copy, timed_lines
from tests.hub.test_admission import rig as rig

THREAD_NS = admission._thread_ns  # pyright: ignore[reportPrivateUsage]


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
def test_the_branch_a_claim_continues_from_is_read_while_the_agents_of_the_hive_are_still_counted(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    rig.store.update(SLUG, repo_origin="github.com/acme/app")
    rig.rows["t1"]["branch"] = "engineer-old"
    asked = Event()
    during: list[bool] = []
    full = rig.admitter._full

    def graphql(query: str, variables: dict[str, str], run: Any = None, timeout: float = 0) -> dict[str, Any]:
        asked.set()
        return {"repository": {"b0": {"target": {"oid": "abc123"}}}}

    def count_agents(*args: Any) -> str:
        during.append(asked.wait(10))
        return full(*args)

    monkeypatch.setattr(merge_queue, "graphql", graphql)
    monkeypatch.setattr(rig.admitter, "_full", count_agents)

    admitted = rig.admitter.admit(SLUG, ask())

    assert during == [True]
    assert admitted["task"]["reclaim"]["remote_head"] == "abc123"


@pytest.mark.feature("claim-waits-side-by-side")
def test_agent_lists_that_cannot_be_read_ahead_stop_no_claim(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    ahead = Mock(side_effect=RuntimeError("broken read"))
    monkeypatch.setattr(rig.admitter, "_lists_ahead", ahead)

    assert rig.admitter.admit(SLUG, ask()) is not None
    ahead.assert_called_once_with(SLUG)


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
    monkeypatch.setattr(masters, "seat_holders", lambda opened, slug: opened.agents(slug))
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
    [line] = timed_lines(printed.out)
    assert printed.err == ""
    assert line.startswith(
        f"hub: events admission swarm={SLUG} task=t1 hive=hive-a in time: finished after 0 ms release=0 held=0 "
    )
    assert line.endswith(
        f" primed=0 transfer=0 cpu=0 runqueue=0 process_id={os.getpid()} native_thread_id={get_native_id()}"
    )


@pytest.mark.feature("hub-admission-serving-identity")
@pytest.mark.parametrize("late", [False, True])
def test_a_completed_claim_names_the_process_and_native_thread_of_its_local_writer(
    rig: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    late: bool,
) -> None:
    identities: list[tuple[int, int]] = []
    update = rig.ledger.update_task

    def write_task(*args: Any, **fields: Any) -> dict[str, Any]:
        identities.append((os.getpid(), get_native_id()))
        return update(*args, **fields)

    monkeypatch.setattr(rig.ledger, "update_task", write_task)
    if late:
        rig.admitter.clock = late_clock(1)

    with ThreadPoolExecutor(max_workers=1) as serving:
        admitted = serving.submit(copy_context().run, rig.admitter.admit, SLUG, ask()).result()

    assert admitted is not None
    assert rig.store.claimant(SLUG, "t1") == admitted["name"]
    printed = capsys.readouterr()
    [line] = timed_lines(printed.err if late else printed.out)
    assert timed_lines(printed.out if late else printed.err) == []
    identity = re.search(r"\bprocess_id=(\d+) native_thread_id=(\d+)\b", line)
    assert identity is not None
    assert [tuple(map(int, identity.groups()))] == identities
    assert identities[0][1] != get_native_id()


@pytest.mark.feature("hub-admission-step-timing")
@pytest.mark.parametrize(
    "read, step", [("_heads", "heads"), ("_seeds", "copied"), ("seat_memory", "notes"), ("place", "placed")]
)
def test_a_claim_line_names_which_read_beside_the_ledger_write_the_claim_waited_for(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], read: str, step: str
) -> None:
    now, aside = [7_000], rig.admitter._aside
    rig.admitter.clock = lambda: now[0]

    def beside(side: Any) -> Any:
        started = aside(side)
        if getattr(getattr(side, "func", None), "__name__", "") != read:
            return started

        def late() -> Any:
            now[0] += 700
            return started.result()

        return SimpleNamespace(result=late)

    monkeypatch.setattr(rig.admitter, "_aside", beside)

    rig.admitter.admit(SLUG, ask())

    [line] = timed_lines(capsys.readouterr().out)
    waited = {name: 700 if name == step else 0 for name in ("heads", "copied", "notes", "placed")}
    named = " ".join(f"{name}={ms}" for name, ms in waited.items())
    assert f" ledger=0 {named} continuation=0 " in line


@pytest.mark.feature("hub-admission-request-counts")
def test_a_claim_line_names_the_store_requests_of_each_step_and_those_made_one_after_another(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    read = rig.ledger.task

    def ask_store() -> None:
        with store_calls.request():
            pass

    def read_task(*args: Any, **fields: Any) -> Any:
        beside = Thread(target=copy_context().run, args=(ask_store,))
        beside.start()
        beside.join()
        ask_store()
        ask_store()
        return read(*args, **fields)

    monkeypatch.setattr(rig.ledger, "task", read_task)
    monkeypatch.setattr(rig.admitter, "_lists_ahead", Mock())

    assert rig.admitter.admit(SLUG, ask()) is not None

    timings, _, requests = capsys.readouterr().out.strip().partition(" requests ")
    assert timings.endswith(
        f" primed=0 transfer=0 cpu=0 runqueue=0 process_id={os.getpid()} native_thread_id={get_native_id()}"
    )
    assert re.search(r"\brow=3/2/\d+ ", requests)
    assert re.search(r" rest=\d+/\d+/\d+ request_waits=\{.+\}$", requests)


@pytest.mark.feature("hub-admission-thread-time")
def test_a_claim_line_names_the_processor_time_of_its_thread_and_its_wait_for_a_processor(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(admission, "_thread_ns", THREAD_NS)

    rig.admitter.admit(SLUG, ask())

    [line] = timed_lines(capsys.readouterr().out)
    assert re.search(
        rf" transfer=0 cpu=\d+ runqueue=\d+ process_id={os.getpid()} native_thread_id={get_native_id()}$", line
    )


@pytest.mark.feature("hub-admission-thread-time")
@pytest.mark.parametrize(
    "counted, named", [("9000000 {} 4", "cpu=3 runqueue=7"), ("9000000", "cpu=3"), (None, "cpu=3")]
)
def test_a_claim_line_counts_its_thread_from_the_start_of_the_claim_and_only_what_the_system_counts(
    rig: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    counted: str | None,
    named: str,
) -> None:
    kernel, ran = tmp_path / "schedstat", [40_000_000]
    read = rig.ledger.task

    def count(stood_in_line: int) -> None:
        if counted is not None:
            kernel.write_text(counted.format(stood_in_line))

    def read_task(*args: Any, **fields: Any) -> Any:
        ran[0] = 43_900_000
        count(57_500_000)
        return read(*args, **fields)

    count(50_000_000)
    monkeypatch.setattr(admission, "_thread_ns", THREAD_NS)
    monkeypatch.setattr(admission, "THREAD_SCHEDULED", kernel)
    monkeypatch.setattr(admission.time, "thread_time_ns", lambda: ran[0])
    monkeypatch.setattr(rig.ledger, "task", read_task)

    assert rig.admitter.admit(SLUG, ask()) is not None

    [line] = timed_lines(capsys.readouterr().out)
    assert line.endswith(f" transfer=0 {named} process_id={os.getpid()} native_thread_id={get_native_id()}")


@pytest.mark.feature("hub-claim-one-write")
def test_what_a_claim_is_refused_for_names_no_report_of_the_hive(rig: SimpleNamespace) -> None:
    request, offer = ask(), "agentihooks:swarm:sw:spoke-admission:t1:0"
    report = set(admission_keys.hive(rig.store, "hive-a"))
    held = admission_keys.claimed(rig.store, SLUG, "t1", offer)

    assert report <= set(admission_keys.judged(rig.store, SLUG, request, offer))
    assert report.isdisjoint(held)
    assert {rig.store.key(SLUG, "claim", "t1"), rig.store.key(SLUG, "agents")} <= set(held)
    assert report <= set(admission_keys.counted(rig.store, [SLUG], request, offer))
