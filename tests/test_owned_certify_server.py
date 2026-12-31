from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any, cast
from unittest.mock import MagicMock, Mock

import pytest

from scripts import mcp_daemon, owned_launches
from scripts.profiles import certify

pytestmark = pytest.mark.xdist_group(name="mcp-sdk")


def server_stub(monkeypatch: pytest.MonkeyPatch, *, opened: bool = True) -> MagicMock:
    server = MagicMock(pid=99999999, returncode=0)
    server.poll.return_value = None if opened else 0
    server.wait.return_value = 0
    monkeypatch.setattr(mcp_daemon, "port_open", lambda *args, **kwargs: opened)
    monkeypatch.setattr(certify.subprocess, "Popen", Mock(return_value=server))
    return server


@pytest.mark.feature("owned-resource-provenance")
def test_certification_server_reserves_before_spawn_and_keeps_filtered_environment_and_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry = tmp_path / "registry"
    monkeypatch.setenv("AGENTIHOOKS_OWNED_REGISTRY_HOME", str(registry))
    server = server_stub(monkeypatch)
    log = tmp_path / "server.log"
    asked = {"PATH": os.defpath, "HOME": str(tmp_path), "AGENTIHOOKS_OWNED_LAUNCH": "stale-ticket"}

    def spawn(command: Sequence[str], **kwargs: Any) -> MagicMock:
        [record] = owned_launches.read_records(registry)
        assert record["kind"] == "proof-server" and record["identity"] is None
        assert record["owner"] == owned_launches.identity(os.getpid(), Path("/proc"))
        assert command == [sys.executable, "-m", "hooks.mcp"]
        assert set(kwargs) == {"cwd", "env", "stdout", "stderr"}
        assert kwargs["cwd"] == certify.ROOT
        assert kwargs["stdout"] is kwargs["stderr"]
        assert kwargs["stdout"].name == str(log) and not kwargs["stdout"].closed
        env = kwargs["env"]
        assert env["AGENTIHOOKS_OWNED_LAUNCH"] == record["id"]
        assert env["AGENTIHOOKS_OWNED_HOME"] == env["AGENTIHOOKS_OWNED_REGISTRY_HOME"] == str(registry)
        assert env["PATH"] == os.defpath and env["HOME"] == str(tmp_path)
        assert env["MCP_TRANSPORT"] == "streamable-http" and env["MCP_HOST"] == "127.0.0.1"
        assert int(env["MCP_PORT"]) > 0
        return server

    monkeypatch.setattr(certify.subprocess, "Popen", spawn)
    with certify.serving(asked, log) as (port, pid):
        assert port > 0 and pid == server.pid
        [record] = owned_launches.read_records(registry)
        assert record["phase"] == "running"
    assert asked == {"PATH": os.defpath, "HOME": str(tmp_path), "AGENTIHOOKS_OWNED_LAUNCH": "stale-ticket"}
    server.terminate.assert_called_once()
    server.wait.assert_called_once_with(timeout=15)


@pytest.mark.feature("owned-resource-provenance")
@pytest.mark.parametrize("error", [OSError, ValueError])
def test_certification_ticket_failure_starts_no_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: type[Exception]
) -> None:
    server_stub(monkeypatch)
    spawn = certify.subprocess.Popen
    monkeypatch.setattr(owned_launches, "prepare_process", Mock(side_effect=error("registry unavailable")))
    with pytest.raises(error, match="registry unavailable"):
        with certify.serving({}, tmp_path / "server.log"):
            pass
    assert isinstance(spawn, Mock)
    spawn.assert_not_called()


@pytest.mark.feature("owned-resource-provenance")
def test_certification_parent_claim_failure_preserves_termination_and_wait(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server = server_stub(monkeypatch)
    monkeypatch.setattr(owned_launches, "claim_process", Mock(side_effect=OSError("claim unavailable")))
    with pytest.raises(OSError, match="claim unavailable"):
        with certify.serving({}, tmp_path / "server.log"):
            pass
    server.terminate.assert_called_once()
    server.wait.assert_called_once_with(timeout=15)


@pytest.mark.feature("owned-resource-provenance")
def test_certification_failed_readiness_keeps_the_record_and_original_error_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry = tmp_path / "registry"
    monkeypatch.setenv("AGENTIHOOKS_OWNED_REGISTRY_HOME", str(registry))
    server = server_stub(monkeypatch, opened=False)
    with pytest.raises(RuntimeError, match="the MCP server did not start"):
        with certify.serving({}, tmp_path / "server.log"):
            pass
    [record] = owned_launches.read_records(registry)
    assert record["kind"] == "proof-server" and record["phase"] == "running"
    server.terminate.assert_called_once()
    server.wait.assert_called_once_with(timeout=15)


@pytest.mark.feature("owned-resource-provenance")
def test_real_certification_server_self_claims_http_in_its_selected_registry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry = tmp_path / "registry"
    monkeypatch.setenv("AGENTIHOOKS_OWNED_REGISTRY_HOME", str(registry))
    env = {
        **os.environ,
        "AGENTIHOOKS_OWNED_REGISTRY_HOME": str(registry),
        "MCP_CATEGORIES": "doctrine",
        "MCP_STATELESS_HTTP": "true",
    }
    original = subprocess.Popen
    children: list[subprocess.Popen[bytes]] = []

    def spawn(command: Sequence[str], **kwargs: Any) -> subprocess.Popen[bytes]:
        child = cast("subprocess.Popen[bytes]", original(command, **kwargs))
        children.append(child)
        return child

    monkeypatch.setattr(certify.subprocess, "Popen", spawn)
    with certify.serving(env, tmp_path / "server.log") as (port, pid):
        assert port > 0 and pid == children[0].pid
        [record] = owned_launches.read_records(registry)
        assert record["kind"] == "proof-server" and record["phase"] == "running"
        assert record["identity"] == owned_launches.identity(pid, Path("/proc"))
        assert record["owner"] == owned_launches.identity(os.getpid(), Path("/proc"))
        assert record["client_mode"] == "stateless-http"
    assert len(children) == 1 and children[0].poll() is not None
