from __future__ import annotations

import importlib
import json
import os
import signal
from dataclasses import replace
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from hooks.lifecycle import owned_records
from hooks.lifecycle.liveness import Snapshot
from hooks.proc import Process, processes

KINDS = (
    "tool-server",
    "hook-helper",
    "serena-server",
    "codex-app-server",
    "codex-attach",
    "codex-inbox",
    "herdr-pane",
    "herdr-session",
    "trial-server",
    "proof-server",
    "install-folder",
    "container",
    "scheduler-supervisor",
    "bounded-child",
)
PROCESS_KINDS = tuple(kind for kind in KINDS if kind not in {"herdr-pane", "install-folder", "container"})
SERVING_KINDS = tuple(kind for kind in PROCESS_KINDS if owned_records.POLICIES[kind].server)


def owned() -> ModuleType:
    return importlib.import_module("hooks.lifecycle.owned")


def process(proc: Path, pid: int, start: int, command: str = "helper") -> None:
    entry = proc / str(pid)
    entry.mkdir(parents=True, exist_ok=True)
    (entry / "fd").mkdir(exist_ok=True)
    task = entry / "task" / str(pid)
    task.mkdir(parents=True, exist_ok=True)
    (task / "children").write_text("")
    fields = ["S", "1", str(pid), str(pid)] + ["0"] * 15 + [str(start), "0"]
    (entry / "stat").write_text(f"{pid} ({command}) " + " ".join(fields))
    (entry / "comm").write_text(command)
    (entry / "cmdline").write_bytes(command.encode() + b"\0")


@pytest.fixture
def machine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    for kind, policy in owned().POLICIES.items():
        monkeypatch.setitem(owned().POLICIES, kind, replace(policy, ends=False))
    proc = tmp_path / "proc"
    boot = proc / "sys/kernel/random/boot_id"
    boot.parent.mkdir(parents=True)
    boot.write_text("boot-one")
    process(proc, 101, 1001)
    process(proc, 102, 1002, "owner")
    return proc, tmp_path / "state"


def snapshot(proc: Path, now: float = 1000) -> Snapshot:
    return Snapshot("boot-one", now, now, processes(proc))


def register(machine: tuple[Path, Path], kind: str = "hook-helper") -> str:
    proc, home = machine
    return owned().record_process(kind, 101, owner_pid=102, home=home, proc=proc, now=10)


def end_owner(proc: Path) -> None:
    (proc / "102").rename(proc / "ended-owner")


@pytest.mark.feature("owned-resource-provenance")
def test_policy_table_names_every_started_kind() -> None:
    policies = owned().POLICIES
    assert set(KINDS) <= set(policies)
    for kind in KINDS:
        policy = policies[kind]
        assert policy.owner and policy.liveness and policy.graceful and policy.forced
        assert policy.grace_seconds >= 0 and policy.force_after_seconds > 0


@pytest.mark.feature("owned-resource-provenance")
def test_registration_persists_both_exact_identities(machine: tuple[Path, Path]) -> None:
    proc, home = machine
    record_id = register(machine)
    from hooks.lifecycle.owned_records import read_records

    record = read_records(home)[0]
    assert record["id"] == record_id
    assert record["identity"] == {"boot_id": "boot-one", "pid": 101, "start_time": 1001}
    assert record["owner"] == {"boot_id": "boot-one", "pid": 102, "start_time": 1002}
    assert record["created_at"] == 10
    assert len(owned().read_records(home)) == 1
    assert (proc / "101/stat").exists()


@pytest.mark.feature("owned-resource-provenance")
@pytest.mark.parametrize("kind", PROCESS_KINDS)
def test_every_process_policy_preserves_live_owner(
    machine: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    proc, home = machine
    register(machine, kind)
    clients = Mock(return_value=False)
    monkeypatch.setattr(owned(), "clients", clients)
    report = owned().sweep_owned(snapshot(proc), home, act=True, proc=proc)
    assert report["records"][0]["action"] == "keep"
    assert "owner alive" in report["records"][0]["reason"]
    clients.assert_not_called()


@pytest.mark.feature("owned-resource-provenance")
@pytest.mark.parametrize("kind", PROCESS_KINDS)
def test_every_process_policy_reports_dead_owner_before_activation(
    machine: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    proc, home = machine
    register(machine, kind)
    end_owner(proc)
    monkeypatch.setattr(owned(), "clients", lambda *_: False)
    send = Mock()
    monkeypatch.setattr(owned(), "send_signal", send)
    owned().sweep_owned(snapshot(proc, 100), home, act=True, proc=proc)
    report = owned().sweep_owned(snapshot(proc, 1000000), home, act=True, proc=proc)
    assert report["records"][0]["action"] == "would terminate"
    assert "owner gone" in report["records"][0]["reason"]
    send.assert_not_called()
    assert report["cpu_ns"] >= 0 and report["child_cpu_ns"] >= 0
    assert len((home / "gc-owned.jsonl").read_text().splitlines()) == 2


@pytest.mark.feature("owned-resource-provenance")
@pytest.mark.parametrize("client_state", [True, None])
def test_connected_or_unknown_clients_are_kept(
    machine: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, client_state: bool | None
) -> None:
    proc, home = machine
    register(machine)
    end_owner(proc)
    monkeypatch.setattr(owned(), "clients", lambda *_: client_state)
    report = owned().sweep_owned(snapshot(proc), home, act=True, proc=proc)
    assert report["records"][0]["action"] == "keep"
    assert "client" in report["records"][0]["reason"]


@pytest.mark.feature("owned-resource-provenance")
def test_unreadable_owner_identity_is_uncertain_not_dead(
    machine: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    proc, home = machine
    register(machine)
    (proc / "102/stat").write_text("unreadable identity")
    monkeypatch.setattr(owned(), "clients", lambda *_: False)
    report = owned().sweep_owned(snapshot(proc), home, act=True, proc=proc)
    assert report["records"][0]["action"] == "keep"
    assert "owner uncertain" in report["records"][0]["reason"]


@pytest.mark.feature("owned-resource-provenance")
def test_missing_identity_is_retained_as_an_uncertain_launch(machine: tuple[Path, Path]) -> None:
    proc, home = machine
    record_id = owned().record_process("hook-helper", 999, owner_pid=102, home=home, proc=proc, now=10)
    report = owned().sweep_owned(snapshot(proc), home, act=True, proc=proc)
    assert record_id and report["records"][0]["action"] == "keep"
    assert "unproven launch" in report["records"][0]["reason"]


@pytest.mark.feature("owned-resource-provenance")
def test_reused_target_and_live_agent_are_never_signalled(
    machine: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    proc, home = machine
    register(machine)
    end_owner(proc)
    monkeypatch.setattr(owned(), "clients", lambda *_: False)
    process(proc, 101, 1001, "codex")
    report = owned().sweep_owned(snapshot(proc), home, act=True, proc=proc)
    assert "live agent" in report["records"][0]["reason"]
    process(proc, 101, 9999)
    report = owned().sweep_owned(snapshot(proc), home, act=True, proc=proc)
    assert "identity changed" in report["records"][0]["reason"]
    assert report["records"][0]["action"] == "keep"


@pytest.mark.feature("hung-search-server-ended")
def test_a_record_whose_number_went_to_another_process_is_cleared_after_its_reason_is_logged(
    machine: tuple[Path, Path],
) -> None:
    proc, home = machine
    register(machine)
    process(proc, 101, 9999)
    (row,) = owned().sweep_owned(snapshot(proc), home, act=True, proc=proc)["records"]
    assert (row["action"], row["reason"]) == ("keep", "resource identity changed")
    assert owned().read_records(home) == []


@pytest.mark.feature("hung-search-server-ended")
def test_an_agent_started_from_a_worker_thread_of_the_server_protects_it(machine: tuple[Path, Path]) -> None:
    proc, _ = machine
    process(proc, 103, 1003, "claude")
    worker = proc / "101/task/777"
    worker.mkdir()
    (worker / "children").write_text("103 ")
    assert owned().protected_agent(101, snapshot(proc), proc) is True


@pytest.mark.feature("codex-renewal-never-cut")
@pytest.mark.parametrize(
    ("argv", "comm", "agent"),
    [
        (("/opt/venv/bin/python", "/opt/venv/bin/agentihooks", "codex", "refresh"), "agentihooks", False),
        (("/usr/bin/agentihooks", "codex", "refresh"), "agentihooks", False),
        (("/opt/venv/bin/python", "/opt/venv/bin/agentihooks", "codex", "resume"), "agentihooks", True),
        (("/usr/bin/agentihooks", "codex"), "agentihooks", True),
        (("/usr/bin/agentihooks", "codex", "refresh"), "codex", True),
        (("/usr/bin/codex", "agentihooks", "codex", "refresh"), "node", True),
    ],
)
def test_only_our_own_codex_renewal_is_not_read_as_a_live_agent(
    machine: tuple[Path, Path], argv: tuple[str, ...], comm: str, agent: bool
) -> None:
    proc, _ = machine
    process(proc, 101, 1001, comm)
    (proc / "101" / "cmdline").write_bytes(b"".join(arg.encode() + b"\0" for arg in argv))
    assert owned().protected_agent(101, snapshot(proc), proc) is agent


@pytest.mark.feature("owned-resource-provenance")
def test_unknown_kinds_fail_registration(machine: tuple[Path, Path]) -> None:
    proc, home = machine
    with pytest.raises(ValueError, match="kind"):
        owned().record_process("unlisted", 101, owner_pid=102, home=home, proc=proc)


@pytest.mark.feature("owned-resource-provenance")
def test_unrecorded_known_process_is_not_adopted(machine: tuple[Path, Path]) -> None:
    proc, home = machine
    process(proc, 103, 1003, "hooks.mcp")
    report = owned().sweep_owned(snapshot(proc), home, act=True, proc=proc)
    assert report["records"] == []


@pytest.mark.feature("owned-resource-provenance")
def test_term_is_durable_and_kill_waits_for_a_later_sweep(
    machine: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    proc, home = machine
    record_id = register(machine)
    end_owner(proc)
    monkeypatch.setattr(owned(), "clients", lambda *_: False)
    owned().sweep_owned(snapshot(proc, 100), home, act=True, proc=proc)
    initial = owned().sweep_owned(snapshot(proc), home, act=True, proc=proc)
    owned().approve_audit(home, initial["audit_id"], {record_id: "independent owner and client comparison"}, proc=proc)
    events: list[int] = []

    def send(record: dict, sig: int, proc: Path, *, home: Path, snap: Snapshot) -> None:
        pending = owned().read_records(home)[0]
        assert pending["phase"] == "terminating"
        audit = json.loads((home / "gc-owned.jsonl").read_text().splitlines()[-1])
        assert audit["records"][0]["action"] in {"term", "kill"}
        events.append(sig)

    monkeypatch.setattr(owned(), "send_signal", send)
    first = owned().sweep_owned(snapshot(proc, 1001), home, act=True, proc=proc)
    assert events == [signal.SIGTERM]
    assert first["records"][0]["action"] == "term"
    owned().sweep_owned(snapshot(proc, 1001), home, act=True, proc=proc)
    assert events == [signal.SIGTERM]
    owned().sweep_owned(snapshot(proc, 2000), home, act=True, proc=proc)
    assert events == [signal.SIGTERM, signal.SIGKILL]


@pytest.mark.feature("owned-resource-provenance")
def test_reviewed_receipt_cannot_cross_boot_or_changed_audit(
    machine: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    proc, home = machine
    record_id = register(machine)
    end_owner(proc)
    monkeypatch.setattr(owned(), "clients", lambda *_: False)
    owned().sweep_owned(snapshot(proc, 100), home, act=True, proc=proc)
    initial = owned().sweep_owned(snapshot(proc), home, act=True, proc=proc)
    with pytest.raises(ValueError, match="comparison"):
        owned().approve_audit(home, initial["audit_id"], {}, proc=proc)
    owned().approve_audit(home, initial["audit_id"], {record_id: "matched independent observation"}, proc=proc)
    (proc / "sys/kernel/random/boot_id").write_text("boot-two")
    report = owned().sweep_owned(snapshot(proc), home, act=True, proc=proc)
    assert report["records"][0]["action"] == "keep"
    assert "boot" in report["records"][0]["reason"]


@pytest.mark.feature("owned-resource-provenance")
def test_owner_or_client_reappearance_prevents_force(
    machine: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    proc, home = machine
    record_id = register(machine)
    end_owner(proc)
    monkeypatch.setattr(owned(), "clients", lambda *_: False)
    owned().sweep_owned(snapshot(proc, 100), home, act=True, proc=proc)
    report = owned().sweep_owned(snapshot(proc), home, act=True, proc=proc)
    owned().approve_audit(home, report["audit_id"], {record_id: "compared"}, proc=proc)
    send = Mock()
    monkeypatch.setattr(owned(), "send_signal", send)
    owned().sweep_owned(snapshot(proc, 1001), home, act=True, proc=proc)
    process(proc, 102, 1002, "owner")
    owned().sweep_owned(snapshot(proc, 2000), home, act=True, proc=proc)
    assert send.call_count == 1
    (proc / "102").rename(proc / "ended-again")
    monkeypatch.setattr(owned(), "clients", lambda *_: True)
    owned().sweep_owned(snapshot(proc, 2001), home, act=True, proc=proc)
    assert send.call_count == 1


def read_at(monkeypatch: pytest.MonkeyPatch, now: float) -> None:
    from hooks.lifecycle import owned_clients

    monkeypatch.setattr(owned_clients, "time", SimpleNamespace(time=lambda: now))


@pytest.mark.feature("owned-resource-provenance")
def test_a_server_that_wrote_a_report_needs_a_fresh_one(
    machine: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    proc, home = machine
    record_id = register(machine, "tool-server")
    record = owned().read_records(home)[0]
    from hooks.lifecycle.owned_clients import clients

    read_at(monkeypatch, 1000)
    assert clients(record, snapshot(proc), home, proc) is False
    owned().publish_clients(record_id, 101, 0, home=home, proc=proc, now=999)
    assert owned().clients(record, snapshot(proc), home, proc) is False
    read_at(monkeypatch, 2000)
    assert owned().clients(record, snapshot(proc, 2000), home, proc) is None
    owned().publish_clients(record_id, 101, 1, home=home, proc=proc, now=1000)
    assert owned().clients(record, snapshot(proc), home, proc) is True


@pytest.mark.feature("owned-client-report-newer-than-snapshot")
@pytest.mark.parametrize(
    ("count", "told_at", "expected"),
    [
        pytest.param(0, 1004, False, id="written after the snapshot"),
        pytest.param(0, 1005, False, id="written the moment it is read"),
        pytest.param(0, 995, False, id="ten seconds old"),
        pytest.param(0, 994.9, None, id="older than ten seconds"),
        pytest.param(0, 1005.1, None, id="from the future"),
        pytest.param(1, 1004, True, id="a client"),
    ],
)
def test_the_age_of_a_client_report_is_taken_when_it_is_read(
    machine: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, count: int, told_at: float, expected: bool | None
) -> None:
    proc, home = machine
    record_id = register(machine, "tool-server")
    (record,) = owned().read_records(home)
    owned().publish_clients(record_id, 101, count, home=home, proc=proc, now=told_at)
    read_at(monkeypatch, 1005)
    assert owned().clients(record, snapshot(proc, 1000), home, proc) is expected


@pytest.mark.feature("owned-client-report-newer-than-snapshot")
def test_a_report_of_another_process_stays_uncertain(
    machine: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    proc, home = machine
    record_id = register(machine, "tool-server")
    (record,) = owned().read_records(home)
    owned().publish_clients(record_id, 101, 0, home=home, proc=proc, now=1004)
    path = home / "owned-clients" / f"{record_id}.json"
    told = json.loads(path.read_text())
    told["identity"]["start_time"] += 1
    path.write_text(json.dumps(told))
    read_at(monkeypatch, 1005)
    assert owned().clients(record, snapshot(proc, 1000), home, proc) is None


@pytest.mark.feature("owned-client-report-newer-than-snapshot")
@pytest.mark.parametrize("kind", SERVING_KINDS)
def test_an_ownerless_server_is_ended_although_its_report_is_newer_than_the_snapshot(
    machine: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    proc, home = machine
    switch_on(monkeypatch, kind)
    record_id = register(machine, kind)
    end_owner(proc)
    sent = Mock()
    monkeypatch.setattr(owned().os, "pidfd_open", lambda _: os.open(os.devnull, os.O_RDONLY))
    monkeypatch.setattr(owned().signal, "pidfd_send_signal", sent)

    def swept(at: float) -> dict[str, Any]:
        owned().publish_clients(record_id, 101, 0, home=home, proc=proc, now=at + 4)
        read_at(monkeypatch, at + 5)
        return owned().sweep_owned(snapshot(proc, at), home, act=True, proc=proc)["records"][0]

    assert swept(100)["reason"] == "owner gone, confirmation grace remains"
    sent.assert_not_called()
    row = swept(1000)
    assert (row["action"], row["reason"]) == ("term", "owner gone and no client")
    assert [call.args[1] for call in sent.call_args_list] == [signal.SIGTERM]


@pytest.mark.feature("owned-resource-baseline")
def test_current_sweep_shares_snapshot_scope_and_report_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from hooks.lifecycle import run

    snap = Snapshot("boot-one", 1000, 1000, {101: Process(101, 1, 101, 101, 1001, "S", "helper", ("helper",))})
    server = Mock(return_value=[])
    codex = Mock(return_value=[])
    login = Mock(return_value=[])
    monkeypatch.setattr(run, "sweep_servers", server)
    monkeypatch.setattr(run, "sweep_codex_homes", codex)
    monkeypatch.setattr(run, "sweep_login_folders", login)
    report = run.sweep([], snap, tmp_path, scope="/isolated")
    server.assert_called_once_with(snap.table, tmp_path, "/isolated", False)
    codex.assert_called_once_with(snap, tmp_path, "/isolated", False)
    login.assert_called_once_with(snap, tmp_path, "/isolated", False)
    assert report["ledger_servers"] == []


@pytest.mark.feature("owned-resource-provenance")
def test_existing_sweep_calls_owned_collector_with_the_same_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hooks.lifecycle import run

    snap = snapshot(tmp_path)
    collector = Mock(return_value={"records": [], "cpu_ns": 17, "child_cpu_ns": 0})
    monkeypatch.setattr(run, "sweep_owned", collector)
    report = run.sweep([], snap, tmp_path / "state", scope="/isolated")
    collector.assert_called_once_with(snap, tmp_path / "state", "/isolated", False)
    assert report["owned_resources"]["cpu_ns"] == 17
    assert report["cpu_ns"] >= 0


@pytest.mark.feature("owned-resource-provenance")
def test_grace_starts_at_confirmed_owner_loss(machine: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    proc, home = machine
    register(machine)
    end_owner(proc)
    monkeypatch.setattr(owned(), "clients", lambda *_: False)
    first = owned().sweep_owned(snapshot(proc, 1000000), home, act=True, proc=proc)
    assert first["records"][0]["action"] == "keep"
    assert "grace" in first["records"][0]["reason"]
    restarted = owned().sweep_owned(snapshot(proc, 1000001), home, act=True, proc=proc)
    assert restarted["records"][0]["action"] == "keep"
    expired = owned().sweep_owned(snapshot(proc, 1000100), home, act=True, proc=proc)
    assert expired["records"][0]["action"] == "would terminate"


@pytest.mark.feature("owned-resource-provenance")
def test_changed_review_evidence_does_not_authorize_signal(
    machine: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    proc, home = machine
    record_id = register(machine)
    end_owner(proc)
    monkeypatch.setattr(owned(), "clients", lambda *_: False)
    owned().sweep_owned(snapshot(proc, 100), home, act=True, proc=proc)
    report = owned().sweep_owned(snapshot(proc), home, act=True, proc=proc)
    owned().approve_audit(home, report["audit_id"], {record_id: "compared"}, proc=proc)
    original = home / "gc-owned-reviewed-audit.json"
    changed = json.loads(original.read_text())
    changed["boot_id"] = "changed"
    original.write_text(json.dumps(changed))
    send = Mock()
    monkeypatch.setattr(owned(), "send_signal", send)
    report = owned().sweep_owned(snapshot(proc, 1001), home, act=True, proc=proc)
    assert report["records"][0]["action"] == "would terminate"
    send.assert_not_called()


@pytest.mark.feature("owned-resource-provenance")
def test_pidfd_is_pinned_before_fresh_client_recheck(
    machine: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    proc, home = machine
    record_id = register(machine)
    end_owner(proc)
    monkeypatch.setattr(owned(), "clients", lambda *_: False)
    owned().sweep_owned(snapshot(proc, 100), home, act=True, proc=proc)
    events: list[str] = []

    def opened(pid: int) -> int:
        assert pid == 101
        events.append("pinned")
        monkeypatch.setattr(owned(), "clients", lambda *_: True)
        return 999

    monkeypatch.setattr(owned().os, "pidfd_open", opened)
    closed = Mock()
    sent = Mock()
    original_close = owned().os.close

    def close(handle: int) -> None:
        if handle == 999:
            closed(handle)
        else:
            original_close(handle)

    monkeypatch.setattr(owned().os, "close", close)
    monkeypatch.setattr(owned().signal, "pidfd_send_signal", sent)
    record = next(row for row in owned().read_records(home) if row["id"] == record_id)
    with pytest.raises(ProcessLookupError, match="client"):
        owned().send_signal(record, signal.SIGTERM, proc, home=home, snap=snapshot(proc))
    assert events == ["pinned"]
    sent.assert_not_called()
    closed.assert_called_once_with(999)


@pytest.mark.feature("owned-resource-provenance")
def test_failed_term_cannot_skip_straight_to_force(machine: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch) -> None:
    proc, home = machine
    record_id = register(machine)
    end_owner(proc)
    monkeypatch.setattr(owned(), "clients", lambda *_: False)
    owned().sweep_owned(snapshot(proc, 100), home, act=True, proc=proc)
    initial = owned().sweep_owned(snapshot(proc), home, act=True, proc=proc)
    owned().approve_audit(home, initial["audit_id"], {record_id: "compared"}, proc=proc)
    sent = Mock(side_effect=PermissionError)
    monkeypatch.setattr(owned(), "send_signal", sent)
    owned().sweep_owned(snapshot(proc, 1001), home, act=True, proc=proc)
    sent.side_effect = None
    owned().sweep_owned(snapshot(proc, 2000), home, act=True, proc=proc)
    assert [call.args[1] for call in sent.call_args_list] == [signal.SIGTERM, signal.SIGTERM]


@pytest.mark.feature("owned-resource-provenance")
@pytest.mark.parametrize("kind", ["agent", "operator-session"])
def test_protected_launch_kinds_keep_live_process_and_retire_only_the_record_after_exit(
    machine: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    proc, home = machine
    register(machine, kind)
    end_owner(proc)
    monkeypatch.setattr(owned(), "clients", lambda *_: False)
    first = owned().sweep_owned(snapshot(proc), home, act=True, proc=proc)
    assert first["records"][0]["action"] == "keep"
    assert "protected" in first["records"][0]["reason"]
    (proc / "101").rename(proc / "ended-target")
    final = owned().sweep_owned(snapshot(proc, 2000), home, act=True, proc=proc)
    assert final["records"][0]["reason"] == "resource gone"
    assert owned().read_records(home) == []


def switch_on(monkeypatch: pytest.MonkeyPatch, kind: str) -> None:
    monkeypatch.setitem(owned().POLICIES, kind, replace(owned().POLICIES[kind], ends=True))


@pytest.mark.feature("owned-resource-activation")
def test_the_kinds_whose_log_was_compared_with_live_machines_are_switched_on() -> None:
    assert {kind for kind, policy in owned().POLICIES.items() if policy.ends} == {*PROCESS_KINDS, "install-folder"}


@pytest.mark.feature("owned-resource-activation")
@pytest.mark.parametrize("kind", PROCESS_KINDS)
def test_a_switched_on_kind_ends_a_leftover_nobody_reviewed(
    machine: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    proc, home = machine
    switch_on(monkeypatch, kind)
    register(machine, kind)
    end_owner(proc)
    monkeypatch.setattr(owned(), "clients", lambda *_: False)
    sent = Mock()
    monkeypatch.setattr(owned(), "send_signal", sent)
    owned().sweep_owned(snapshot(proc, 100), home, act=True, proc=proc)
    assert sent.call_count == 0
    first = owned().sweep_owned(snapshot(proc, 1000), home, act=True, proc=proc)
    assert first["records"][0]["action"] == "term"
    assert first["records"][0]["reason"] == "owner gone and no client"
    owned().sweep_owned(snapshot(proc, 2000), home, act=True, proc=proc)
    assert [call.args[1] for call in sent.call_args_list] == [signal.SIGTERM, signal.SIGKILL]


@pytest.mark.feature("owned-resource-activation")
@pytest.mark.parametrize("act", [True, False])
def test_the_switch_of_one_kind_ends_no_other_and_nothing_on_a_report(
    machine: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, act: bool
) -> None:
    proc, home = machine
    switch_on(monkeypatch, "tool-server")
    register(machine, "hook-helper" if act else "tool-server")
    end_owner(proc)
    monkeypatch.setattr(owned(), "clients", lambda *_: False)
    sent = Mock()
    monkeypatch.setattr(owned(), "send_signal", sent)
    owned().sweep_owned(snapshot(proc, 100), home, act=act, proc=proc)
    report = owned().sweep_owned(snapshot(proc, 1000), home, act=act, proc=proc)
    assert report["records"][0]["action"] == "would terminate"
    sent.assert_not_called()


@pytest.mark.feature("owned-resource-activation")
@pytest.mark.parametrize("guard", ["owner", "client", "unknown client", "agent", "reused", "protected"])
def test_the_switch_passes_no_guard(machine: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, guard: str) -> None:
    proc, home = machine
    switch_on(monkeypatch, "tool-server")
    context = owned_records.LaunchContext(protected=guard == "protected")
    owned().record_process("tool-server", 101, owner_pid=102, home=home, proc=proc, now=10, context=context)
    if guard != "owner":
        end_owner(proc)
    state = {"client": True, "unknown client": None}.get(guard, False)
    monkeypatch.setattr(owned(), "clients", lambda *_: state)
    if guard == "agent":
        process(proc, 101, 1001, "claude")
    if guard == "reused":
        process(proc, 101, 5005)
    sent = Mock()
    monkeypatch.setattr(owned(), "send_signal", sent)
    for now in (100, 1000, 2000):
        report = owned().sweep_owned(snapshot(proc, now), home, act=True, proc=proc)
        kept = [] if guard == "reused" and now > 100 else ["keep"]
        assert [row["action"] for row in report["records"]] == kept
    sent.assert_not_called()
