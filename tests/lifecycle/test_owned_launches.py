from __future__ import annotations

import importlib
import json
from pathlib import Path
from types import ModuleType
from unittest.mock import Mock

import pytest

from hooks.lifecycle import owned
from tests.lifecycle.test_owned import process, snapshot


def launches() -> ModuleType:
    return importlib.import_module("scripts.owned_launches")


@pytest.fixture
def machine(tmp_path: Path) -> tuple[Path, Path, Path]:
    proc = tmp_path / "proc"
    boot = proc / "sys/kernel/random/boot_id"
    boot.parent.mkdir(parents=True)
    boot.write_text("boot-one")
    process(proc, 101, 1001)
    owner = tmp_path / "temporary-state"
    owner.mkdir()
    return proc, tmp_path / "durable-state", owner


@pytest.mark.feature("owned-resource-provenance")
def test_launch_ticket_captures_directory_owner_before_a_child_exists(machine: tuple[Path, Path, Path]) -> None:
    proc, home, owner = machine
    record_id = launches().prepare_process("tool-server", owner_directory=owner, home=home, proc=proc)
    record = owned.read_records(home)[0]
    info = owner.stat()
    assert record["id"] == record_id and record["identity"] is None
    assert record["owner"] == {
        "kind": "directory",
        "boot_id": "boot-one",
        "path": str(owner.resolve()),
        "device": info.st_dev,
        "inode": info.st_ino,
    }
    assert record["scope"] == str(owner.resolve())


@pytest.mark.feature("owned-resource-provenance")
@pytest.mark.parametrize("parent_first", [False, True])
def test_child_claim_survives_parent_loss_and_preserves_its_protocol_evidence(
    machine: tuple[Path, Path, Path], monkeypatch: pytest.MonkeyPatch, parent_first: bool
) -> None:
    proc, home, owner = machine
    api = launches()
    record_id = api.prepare_process("tool-server", owner_directory=owner, home=home, proc=proc)
    if parent_first:
        api.claim_process(record_id, 101, home=home, proc=proc)
    monkeypatch.setenv("AGENTIHOOKS_OWNED_LAUNCH", record_id)
    monkeypatch.setenv("AGENTIHOOKS_OWNED_HOME", str(home))
    monkeypatch.setattr(api.os, "getpid", lambda: 101)
    api.claim_environment(stateless_http=True, proc=proc)
    api.claim_process(record_id, 101, home=home, proc=proc)
    record = owned.read_records(home)[0]
    assert record["identity"] == {"boot_id": "boot-one", "pid": 101, "start_time": 1001}
    assert record["client_mode"] == "stateless-http"
    assert "AGENTIHOOKS_OWNED_LAUNCH" not in api.os.environ
    assert "AGENTIHOOKS_OWNED_HOME" not in api.os.environ


@pytest.mark.feature("owned-resource-provenance")
def test_a_claimed_ticket_cannot_be_rebound_to_a_reused_process(machine: tuple[Path, Path, Path]) -> None:
    proc, home, owner = machine
    api = launches()
    record_id = api.prepare_process("tool-server", owner_directory=owner, home=home, proc=proc)
    api.claim_process(record_id, 101, home=home, proc=proc)
    process(proc, 101, 2001)
    with pytest.raises(ValueError, match="identity"):
        api.claim_process(record_id, 101, home=home, proc=proc)
    assert owned.read_records(home)[0]["identity"]["start_time"] == 1001


@pytest.mark.feature("owned-resource-provenance")
@pytest.mark.parametrize("owner_state", ["live", "gone", "replaced", "unreadable"])
def test_directory_ownership_uses_creation_identity_and_keeps_uncertainty(
    machine: tuple[Path, Path, Path], monkeypatch: pytest.MonkeyPatch, owner_state: str
) -> None:
    proc, home, owner = machine
    api = launches()
    record_id = api.prepare_process("tool-server", owner_directory=owner, home=home, proc=proc)
    api.claim_process(record_id, 101, home=home, proc=proc)
    if owner_state in {"gone", "replaced"}:
        owner.rename(owner.with_name("ended-state"))
        if owner_state == "replaced":
            owner.mkdir()
    if owner_state == "unreadable":
        original = Path.stat

        def stat(path: Path, *, follow_symlinks: bool = True) -> object:
            if path == owner:
                raise PermissionError("owner unreadable")
            return original(path, follow_symlinks=follow_symlinks)

        monkeypatch.setattr(Path, "stat", stat)
    monkeypatch.setattr(owned, "clients", lambda *_: False)
    send = Mock()
    monkeypatch.setattr(owned, "send_signal", send)
    owned.sweep_owned(snapshot(proc, 100), home, act=True, proc=proc)
    row = owned.sweep_owned(snapshot(proc, 200), home, act=True, proc=proc)["records"][0]
    if owner_state in {"gone", "replaced"}:
        assert row["action"] == "term"
        send.assert_called_once()
    else:
        assert row["action"] == "keep"
        assert row["reason"] == ("owner alive" if owner_state == "live" else "owner uncertain")
        send.assert_not_called()


@pytest.mark.feature("owned-resource-provenance")
@pytest.mark.parametrize("mode", [True, False, None])
@pytest.mark.parametrize("connected", [True, False, None])
def test_a_server_of_every_http_mode_without_a_report_is_judged_by_the_kernel(
    machine: tuple[Path, Path, Path], monkeypatch: pytest.MonkeyPatch, mode: bool | None, connected: bool | None
) -> None:
    from hooks.lifecycle import owned_clients

    proc, home, owner = machine
    api = launches()
    record_id = api.prepare_process("tool-server", owner_directory=owner, home=home, proc=proc)
    api.claim_process(record_id, 101, home=home, proc=proc, stateless_http=mode)
    record = owned.read_records(home)[0]
    monkeypatch.setattr(owned_clients, "undeclared_clients" if mode is None else "kernel_clients", lambda *_: connected)
    assert owned_clients.clients(record, snapshot(proc), home, proc) is connected


@pytest.mark.feature("reachable-gate-branches")
@pytest.mark.parametrize("report", ["{", "[]", "{}", None], ids=["not-json", "a-list", "no-identity", "a-folder"])
def test_a_client_report_that_cannot_be_read_leaves_the_clients_of_a_server_unknown(
    machine: tuple[Path, Path, Path], monkeypatch: pytest.MonkeyPatch, report: str | None
) -> None:
    from hooks.lifecycle import owned_clients

    proc, home, owner = machine
    api = launches()
    record_id = api.prepare_process("tool-server", owner_directory=owner, home=home, proc=proc)
    api.claim_process(record_id, 101, home=home, proc=proc, stateless_http=False)
    record = owned.read_records(home)[0]
    monkeypatch.setattr(owned_clients, "kernel_clients", lambda *_: False)
    assert owned_clients.clients(record, snapshot(proc), home, proc) is False
    published = home / "owned-clients" / f"{record['id']}.json"
    published.parent.mkdir(parents=True, exist_ok=True)
    if report is None:
        published.mkdir()
    else:
        published.write_text(report)
    assert owned_clients.clients(record, snapshot(proc), home, proc) is None


@pytest.mark.feature("owned-resource-provenance")
def test_incomplete_child_ticket_environment_fails_before_serving(
    machine: tuple[Path, Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    proc, _, _ = machine
    api = launches()
    monkeypatch.setenv("AGENTIHOOKS_OWNED_LAUNCH", "a" * 32)
    monkeypatch.delenv("AGENTIHOOKS_OWNED_HOME", raising=False)
    with pytest.raises(ValueError, match="home"):
        api.claim_environment(stateless_http=True, proc=proc)


@pytest.mark.feature("owned-resource-provenance")
def test_ticket_record_remains_outside_a_deleted_temporary_owner(machine: tuple[Path, Path, Path]) -> None:
    proc, home, owner = machine
    api = launches()
    record_id = api.prepare_process("tool-server", owner_directory=owner, home=home, proc=proc)
    owner.rename(owner.with_name("ended-state"))
    api.claim_process(record_id, 101, home=home, proc=proc)
    record = json.loads(api.record_path(home, record_id).read_text())
    assert record["owner"]["path"] == str(owner)
    assert record["identity"]["pid"] == 101
