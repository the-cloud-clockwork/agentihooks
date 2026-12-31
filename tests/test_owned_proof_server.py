from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, Mock

import pytest

from scripts import owned_launches

pytestmark = pytest.mark.xdist_group(name="mcp-sdk")


def server_stub(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    from scripts.feature_checks import mcp_missing_state as proof

    server = MagicMock(pid=99999999, returncode=0)
    server.__enter__.return_value = server
    server.__exit__.return_value = False
    server.poll.return_value = None
    server.wait.return_value = 0
    monkeypatch.setattr(proof, "home", lambda root, profile: root)
    monkeypatch.setattr(proof.tool_deps, "command_python", lambda: None)
    monkeypatch.setattr(proof.socket, "create_connection", lambda *args, **kwargs: MagicMock())
    monkeypatch.setattr(proof.subprocess, "Popen", Mock(return_value=server))
    return server


@pytest.mark.feature("owned-resource-provenance")
def test_direct_proof_server_reserves_before_spawn_and_preserves_its_marker_and_original_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.feature_checks import mcp_missing_state as proof

    registry = tmp_path / "registry"
    monkeypatch.setenv("AGENTIHOOKS_OWNED_REGISTRY_HOME", str(registry))
    server = server_stub(monkeypatch)
    captured = []

    def spawn(command: Sequence[str], **kwargs: Any) -> MagicMock:
        [record] = owned_launches.read_records(registry)
        assert record["kind"] == "proof-server" and record["identity"] is None
        assert record["owner"] == owned_launches.identity(os.getpid(), Path("/proc"))
        assert command[:2] == [sys.executable, "-c"]
        assert command[2].startswith(proof.BOOTSTRAP)
        assert 'runpy.run_module("hooks.mcp", run_name="__main__")' in command[2]
        assert set(kwargs) == {"cwd", "env", "stdout", "stderr"}
        assert kwargs["cwd"] == proof.ROOT
        assert kwargs["stdout"] == subprocess.DEVNULL and kwargs["stderr"] == subprocess.PIPE
        env = kwargs["env"]
        assert env["AGENTIHOOKS_OWNED_LAUNCH"] == record["id"]
        assert env["AGENTIHOOKS_OWNED_HOME"] == env["AGENTIHOOKS_OWNED_REGISTRY_HOME"] == str(registry)
        assert env["AGENTIHOOKS_MCP_DETACHED_STATE"] == env["AGENTIHOOKS_HOME"] == str(tmp_path / "state")
        assert env["MCP_TRANSPORT"] == "http" and env["MCP_CATEGORIES"] == "doctrine"
        captured.append(record["id"])
        return server

    monkeypatch.setattr(proof.subprocess, "Popen", spawn)
    with proof.serving(root=tmp_path) as (state, port, child):
        assert state == tmp_path / "state" and port > 0 and child is server
        [record] = owned_launches.read_records(registry)
        assert record["id"] == captured[0] and record["phase"] == "running"
    server.kill.assert_called_once()
    server.wait.assert_called_once()


@pytest.mark.feature("owned-resource-provenance")
@pytest.mark.parametrize("error_type", [OSError, ValueError])
def test_direct_proof_ticket_failure_starts_no_server(
    error_type: type[Exception], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.feature_checks import mcp_missing_state as proof

    server = server_stub(monkeypatch)
    spawn = Mock(return_value=server)
    monkeypatch.setattr(proof.subprocess, "Popen", spawn)
    monkeypatch.setattr(owned_launches, "prepare_process", Mock(side_effect=error_type("registry unavailable")))
    with pytest.raises(error_type, match="registry unavailable"):
        with proof.serving(root=tmp_path):
            pass
    spawn.assert_not_called()


@pytest.mark.feature("owned-resource-provenance")
def test_parent_proof_claim_failure_still_kills_and_reaps_its_exact_child(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.feature_checks import mcp_missing_state as proof

    server = server_stub(monkeypatch)
    monkeypatch.setattr(owned_launches, "claim_process", Mock(side_effect=OSError("claim unavailable")))
    with pytest.raises(OSError, match="claim unavailable"):
        with proof.serving(root=tmp_path):
            pass
    server.kill.assert_called_once()
    server.wait.assert_called_once()


@pytest.mark.feature("owned-resource-provenance")
def test_real_direct_proof_server_self_claims_its_http_mode_in_the_selected_registry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.feature_checks import mcp_missing_state as proof

    registry = tmp_path / "registry"
    monkeypatch.setenv("AGENTIHOOKS_OWNED_REGISTRY_HOME", str(registry))
    extra = f"\nimport os\nos.environ['AGENTIHOOKS_OWNED_REGISTRY_HOME'] = {str(registry)!r}\n"
    with proof.serving(marked=False, extra=extra) as (state, port, server):
        [record] = owned_launches.read_records(registry)
        assert record["kind"] == "proof-server" and record["phase"] == "running"
        assert record["identity"] == owned_launches.identity(server.pid, Path("/proc"))
        assert record["owner"] == owned_launches.identity(os.getpid(), Path("/proc"))
        assert record["client_mode"] == "stateless-http"
        assert state != registry and port > 0
    assert server.poll() is not None
