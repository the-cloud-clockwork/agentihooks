from __future__ import annotations

import importlib
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from scripts import mcp_daemon


@pytest.mark.feature("owned-resource-provenance")
def test_detached_spawn_registers_before_launch_and_keeps_its_original_directory_owner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    api = importlib.import_module("scripts.owned_launches")
    state = tmp_path / "temporary-state"
    state.mkdir()
    original = state.stat()
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(state))
    monkeypatch.setenv("AGENTIHOOKS_OWNED_REGISTRY_HOME", str(tmp_path / ".agentihooks"))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    seen: list[dict[str, Any]] = []

    def spawn(*args: Any, **kwargs: Any) -> SimpleNamespace:
        records = api.read_records(tmp_path / ".agentihooks")
        assert len(records) == 1 and records[0]["identity"] is None
        seen.append(kwargs["env"])
        state.rename(tmp_path / "ended-state")
        state.mkdir()
        return SimpleNamespace(pid=os.getpid())

    monkeypatch.setattr(mcp_daemon.subprocess, "Popen", spawn)
    assert mcp_daemon._spawn_detached(sys.executable, "http", str(tmp_path)).pid == os.getpid()
    record = api.read_records(tmp_path / ".agentihooks")[0]
    assert record["owner"]["inode"] == original.st_ino
    assert record["identity"]["pid"] == os.getpid()
    assert seen[0]["AGENTIHOOKS_OWNED_LAUNCH"] == record["id"]
    assert seen[0]["AGENTIHOOKS_OWNED_HOME"] == str(tmp_path / ".agentihooks")


@pytest.mark.feature("owned-resource-provenance")
def test_failed_durable_ticket_prevents_a_detached_child_start(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    api = importlib.import_module("scripts.owned_launches")
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(api, "prepare_process", Mock(side_effect=OSError("registry unavailable")))
    spawn = Mock()
    monkeypatch.setattr(mcp_daemon.subprocess, "Popen", spawn)
    with pytest.raises(OSError, match="registry unavailable"):
        mcp_daemon._spawn_detached(sys.executable, "http", str(tmp_path))
    spawn.assert_not_called()


@pytest.mark.feature("owned-resource-provenance")
def test_launch_registry_import_keeps_the_installer_free_of_hook_runtime() -> None:
    result = subprocess.run(
        [sys.executable, "-c", "import sys; import scripts.owned_launches; assert 'hooks' not in sys.modules"],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.feature("owned-resource-provenance")
@pytest.mark.parametrize("stateless", [True, False])
def test_server_claims_its_launch_before_loading_tools(monkeypatch: pytest.MonkeyPatch, stateless: bool) -> None:
    from hooks import mcp

    api = importlib.import_module("scripts.owned_launches")
    claimed = Mock()
    monkeypatch.setattr(api, "claim_environment", claimed)
    monkeypatch.setenv("MCP_STATELESS_HTTP", "true" if stateless else "false")
    monkeypatch.setattr(mcp, "_share_arenas", Mock(side_effect=RuntimeError("after claim")))
    with pytest.raises(RuntimeError, match="after claim"):
        mcp.serve()
    claimed.assert_called_once_with(stateless_http=stateless)
