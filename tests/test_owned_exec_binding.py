from __future__ import annotations

import json
import os
from pathlib import Path
from unittest.mock import Mock

import pytest

from scripts import owned_exec, owned_launches


def launch_environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, stdio: bool = True) -> tuple[str, ...]:
    registry = tmp_path / "registry"
    monkeypatch.setenv("AGENTIHOOKS_OWNED_REGISTRY_HOME", str(registry))
    monkeypatch.setenv("OWNED_BINDING_SENTINEL", "preserved")
    argv, env = owned_exec.command(["provider", "--stdio"], kind="serena-server", stdio=stdio)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    return argv[3:]


@pytest.mark.feature("owned-resource-provenance")
@pytest.mark.parametrize("change", ["program", "argument", "mode"])
def test_wrapper_refuses_command_or_mode_substitution_before_claim_and_exec(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    launch_environment(tmp_path, monkeypatch)
    executed = Mock()
    monkeypatch.setattr(owned_exec.os, "execvpe", executed)
    variants = {
        "program": ["--", "different-provider", "--stdio"],
        "argument": ["--", "provider", "--different"],
        "mode": ["--no-stdio", "--", "provider", "--stdio"],
    }
    with pytest.raises(ValueError, match="command|binding|execution"):
        owned_exec.main(variants[change])
    executed.assert_not_called()
    [record] = owned_launches.read_records(tmp_path / "registry")
    assert record["identity"] is None and record["phase"] == "pending"
    assert "client_mode" not in record


@pytest.mark.feature("owned-resource-provenance")
def test_wrapper_refuses_a_process_ticket_without_a_reserved_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry = tmp_path / "registry"
    record_id = owned_launches.prepare_process("bounded-child", owner_pid=os.getpid(), home=registry)
    monkeypatch.setenv("AGENTIHOOKS_OWNED_LAUNCH", record_id)
    monkeypatch.setenv("AGENTIHOOKS_OWNED_HOME", str(registry))
    executed = Mock()
    monkeypatch.setattr(owned_exec.os, "execvpe", executed)
    with pytest.raises(ValueError, match="command|binding|execution"):
        owned_exec.main(["--no-stdio", "--", "provider"])
    executed.assert_not_called()
    [record] = owned_launches.read_records(registry)
    assert record["identity"] is None and record["phase"] == "pending"


@pytest.mark.feature("owned-resource-provenance")
@pytest.mark.parametrize("stdio", [True, False])
def test_reserved_wrapper_command_keeps_its_arguments_environment_and_claim_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stdio: bool
) -> None:
    argv = launch_environment(tmp_path, monkeypatch, stdio=stdio)
    executed = Mock()
    monkeypatch.setattr(owned_exec.os, "execvpe", executed)
    owned_exec.main(list(argv))
    executed.assert_called_once()
    program, args, env = executed.call_args.args
    assert program == "provider" and args == ["provider", "--stdio"]
    assert env["OWNED_BINDING_SENTINEL"] == "preserved"
    assert env["AGENTIHOOKS_OWNED_REGISTRY_HOME"] == str(tmp_path / "registry")
    assert "AGENTIHOOKS_OWNED_LAUNCH" not in env and "AGENTIHOOKS_OWNED_HOME" not in env
    [record] = owned_launches.read_records(tmp_path / "registry")
    assert record["identity"] == owned_launches.identity(os.getpid(), Path("/proc"))
    assert record["phase"] == "running"
    assert (record.get("client_mode") == "stdio") is stdio


@pytest.mark.feature("owned-resource-provenance")
def test_reserved_command_binding_keeps_only_an_opaque_digest(tmp_path: Path) -> None:
    registry = tmp_path / "registry"
    marker = "do-not-persist-this-payload"
    owned_exec.command(["provider", "--message", marker], kind="bounded-child", home=registry, stdio=False)
    [record] = owned_launches.read_records(registry)
    assert isinstance(record.get("exec_digest"), str) and len(record["exec_digest"]) == 64
    assert marker not in json.dumps(record)
