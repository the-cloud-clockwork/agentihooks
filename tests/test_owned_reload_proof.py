from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any, cast
from unittest.mock import MagicMock, Mock

import pytest

from scripts import owned_launches
from scripts.feature_checks import server_reload as proof

pytestmark = pytest.mark.xdist_group(name="mcp-sdk")


def server_stub(monkeypatch: pytest.MonkeyPatch, *, opened: bool = True) -> MagicMock:
    server = MagicMock(pid=99999999, returncode=0)
    server.poll.return_value = None
    server.wait.return_value = 0
    monkeypatch.setattr(proof.tool_deps, "command_python", lambda: None)
    monkeypatch.setattr(proof, "_opened", lambda child, port: opened)
    monkeypatch.setattr(proof.subprocess, "Popen", Mock(return_value=server))
    return server


@pytest.mark.feature("owned-resource-provenance")
def test_reload_proof_reserves_the_waiting_owner_before_spawn_and_preserves_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry = tmp_path / "registry"
    monkeypatch.setenv("AGENTIHOOKS_OWNED_REGISTRY_HOME", str(registry))
    monkeypatch.setenv("AGENTIHOOKS_OWNED_HOME", "stale-home")
    monkeypatch.setenv("AGENTIHOOKS_OWNED_LAUNCH", "stale-ticket")
    server = server_stub(monkeypatch)
    captured = []

    def spawn(command: Sequence[str], **kwargs: Any) -> MagicMock:
        [record] = owned_launches.read_records(registry)
        assert record["kind"] == "proof-server" and record["identity"] is None
        assert record["owner"] == owned_launches.identity(os.getpid(), Path("/proc"))
        assert command == [sys.executable, "-m", "hooks.mcp"]
        assert set(kwargs) == {"cwd", "env", "stdout", "stderr"}
        assert kwargs["cwd"] == proof.ROOT
        assert kwargs["stdout"] == kwargs["stderr"] == subprocess.DEVNULL
        env = kwargs["env"]
        assert env["AGENTIHOOKS_OWNED_LAUNCH"] == record["id"]
        assert env["AGENTIHOOKS_OWNED_HOME"] == env["AGENTIHOOKS_OWNED_REGISTRY_HOME"] == str(registry)
        state = Path(env["AGENTIHOOKS_HOME"])
        assert state != registry and state.is_dir()
        assert env["BROADCAST_FILE"] == str(state / "broadcast.json")
        assert env["MCP_TRANSPORT"] == "streamable-http" and env["MCP_HOST"] == proof.HOST
        assert int(env["MCP_PORT"]) > 0
        captured.append(record["id"])
        return server

    monkeypatch.setattr(proof.subprocess, "Popen", spawn)
    with proof.serving() as env:
        assert env is not None
        [record] = owned_launches.read_records(registry)
        assert record["id"] == captured[0] and record["phase"] == "running"
        state = Path(env["AGENTIHOOKS_HOME"])
    assert not state.exists()
    server.kill.assert_called_once()
    server.wait.assert_called_once()


@pytest.mark.feature("owned-resource-provenance")
@pytest.mark.parametrize("error", [OSError, ValueError])
def test_reload_proof_ticket_failure_starts_no_server(monkeypatch: pytest.MonkeyPatch, error: type[Exception]) -> None:
    server_stub(monkeypatch)
    spawn = proof.subprocess.Popen
    monkeypatch.setattr(owned_launches, "prepare_process", Mock(side_effect=error("registry unavailable")))
    with pytest.raises(error, match="registry unavailable"):
        with proof.serving():
            pass
    assert isinstance(spawn, Mock)
    spawn.assert_not_called()


@pytest.mark.feature("owned-resource-provenance")
def test_reload_proof_parent_claim_failure_still_kills_and_reaps_its_server(monkeypatch: pytest.MonkeyPatch) -> None:
    server = server_stub(monkeypatch)
    monkeypatch.setattr(owned_launches, "claim_process", Mock(side_effect=OSError("claim unavailable")))
    with pytest.raises(OSError, match="claim unavailable"):
        with proof.serving():
            pass
    server.kill.assert_called_once()
    server.wait.assert_called_once()


@pytest.mark.feature("owned-resource-provenance")
def test_reload_proof_failed_readiness_keeps_the_record_and_original_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry = tmp_path / "registry"
    monkeypatch.setenv("AGENTIHOOKS_OWNED_REGISTRY_HOME", str(registry))
    server = server_stub(monkeypatch, opened=False)
    with proof.serving() as env:
        assert env is None
        [record] = owned_launches.read_records(registry)
        assert record["kind"] == "proof-server" and record["phase"] == "running"
    server.kill.assert_called_once()
    server.wait.assert_called_once()


@pytest.mark.feature("owned-resource-provenance")
def test_real_reload_proof_server_self_claims_http_in_the_selected_registry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry = tmp_path / "registry"
    monkeypatch.setenv("AGENTIHOOKS_OWNED_REGISTRY_HOME", str(registry))
    monkeypatch.setenv("MCP_STATELESS_HTTP", "true")
    monkeypatch.setenv("MCP_CATEGORIES", "doctrine")
    original = subprocess.Popen
    children: list[subprocess.Popen[bytes]] = []

    def spawn(command: Sequence[str], **kwargs: Any) -> subprocess.Popen[bytes]:
        child = cast("subprocess.Popen[bytes]", original(command, **kwargs))
        children.append(child)
        return child

    monkeypatch.setattr(proof.subprocess, "Popen", spawn)
    with proof.serving() as env:
        assert env is not None
        [record] = owned_launches.read_records(registry)
        assert record["kind"] == "proof-server" and record["phase"] == "running"
        assert record["identity"] == owned_launches.identity(children[0].pid, Path("/proc"))
        assert record["owner"] == owned_launches.identity(os.getpid(), Path("/proc"))
        assert record["client_mode"] == "stateless-http"
        assert Path(env["AGENTIHOOKS_HOME"]) != registry
    assert len(children) == 1 and children[0].poll() is not None
