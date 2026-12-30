from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from scripts import mcp_daemon
from scripts.feature_checks import mcp_missing_state

pytestmark = [pytest.mark.feature("mcp-missing-state"), pytest.mark.wall_clock]


@pytest.mark.feature("mcp-missing-state")
def test_a_detached_server_keeps_a_client_then_ends_after_its_own_folder_is_removed() -> None:
    assert mcp_missing_state.holds()


@pytest.mark.feature("mcp-missing-state")
def test_an_unmarked_shared_server_stays_when_its_state_folder_is_removed() -> None:
    assert mcp_missing_state.unmarked()


@pytest.mark.feature("mcp-missing-state")
def test_a_detached_launch_captures_its_own_absolute_state_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("AGENTIHOOKS_HOME", "state")
    monkeypatch.setenv("AGENTIHOOKS_MCP_DETACHED_STATE", str(tmp_path / "another"))
    with patch.object(mcp_daemon.subprocess, "Popen") as start:
        mcp_daemon._spawn_detached("python", "http", str(tmp_path))
    assert start.call_args.kwargs["env"]["AGENTIHOOKS_MCP_DETACHED_STATE"] == str(tmp_path / "state")


@pytest.mark.feature("mcp-missing-state")
def test_the_fresh_check_detects_a_server_that_keeps_watching_after_folder_removal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        mcp_missing_state,
        "BOOTSTRAP",
        mcp_missing_state.BOOTSTRAP + "\nwatch._watch = lambda mcp: asyncio.sleep(3600)\n",
    )
    assert mcp_missing_state.holds() is False


@pytest.mark.feature("mcp-missing-state")
def test_a_changed_caller_home_does_not_replace_the_captured_launch_folder() -> None:
    extra = '\nimport os\nos.environ["AGENTIHOOKS_HOME"] = os.path.join(os.environ["HOME"], "another")\n'
    with mcp_missing_state.serving(extra=extra) as (state, _port, server):
        assert state.is_dir()
        assert mcp_missing_state.alive(server)


@pytest.mark.feature("mcp-missing-state")
def test_a_live_folder_needs_no_socket_inspection() -> None:
    with mcp_missing_state.serving() as (_state, _port, server):
        assert mcp_missing_state.alive(server)


@pytest.mark.feature("mcp-missing-state")
def test_uncertain_socket_evidence_keeps_the_server() -> None:
    extra = '\nfrom pathlib import Path\n_original = Path.iterdir\nPath.iterdir = lambda path: (_ for _ in ()).throw(PermissionError()) if str(path) == "/proc/self/fd" else _original(path)\n'
    with mcp_missing_state.serving(extra=extra) as (state, _port, server):
        state.rename(state.with_name("removed"))
        assert mcp_missing_state.alive(server)
